#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Generic Day-2 Capacity Watcher & Storage Rebalancing Controller.
#
# Scans opted-in or all non-system StatefulSets, detects pods running on
# ComputeClass fallback tiers (priority index k > 0), walks higher priorities
# (0 .. k-1) to verify reservation, Spot Capacity Advisor, or On-Demand
# ComputeClass status availability, enforces PodDisruptionBudget and optional
# application health gates, and promotes the tail fallback pod using either:
#   - same-storage-reattach: quiesce -> wait for idle fallback node ->
#     scale up onto higher-priority node (skips CSI snapshot when target tier
#     supports the same disk family in all required zones, such as n4 -> c4 on
#     hyperdisk-balanced).
#   - snapshot-hydration: quiesce -> unique CSI VolumeSnapshot -> delete PVC ->
#     wait for idle fallback node -> recreate hydrated PVC -> scale up (required
#     across disk families or zones, such as n2 pd-balanced -> c4
#     hyperdisk-balanced).

set -o errexit
set -o nounset
set -o pipefail

NAMESPACE="${NAMESPACE:-default}"
ALL_NAMESPACES="${ALL_NAMESPACES:-false}"
STATEFULSET="${STATEFULSET:-}"
OPT_IN_ANNOTATION="${OPT_IN_ANNOTATION:-}"
DRY_RUN="${DRY_RUN:-false}"
# Default 900s covers GKE Autopilot's unneeded-node scale-down window (~10m)
# when Warden prevents immediate kubectl drain.
NODE_DELETE_TIMEOUT="${NODE_DELETE_TIMEOUT:-900}"
POD_READY_TIMEOUT="${POD_READY_TIMEOUT:-360}"
CLEANUP_SNAPSHOT="${CLEANUP_SNAPSHOT:-false}"
SNAPSHOT_CLASS="${SNAPSHOT_CLASS:-gke-pd-snapshot-class}"
CHECK_PDB="${CHECK_PDB:-true}"
MAX_REBALANCES_PER_RUN="${MAX_REBALANCES_PER_RUN:-1}"
MIN_SPOT_OBTAINABILITY="${MIN_SPOT_OBTAINABILITY:-0.5}"
PRE_QUIESCE_CMD="${PRE_QUIESCE_CMD:-}"
POST_REBALANCE_CMD="${POST_REBALANCE_CMD:-}"
LEASE_NAME="${LEASE_NAME:-crossgen-stateful-rebalancer-lock}"
LEASE_NAMESPACE="${LEASE_NAMESPACE:-}"
LEASE_DURATION_SECONDS="${LEASE_DURATION_SECONDS:-2400}"
FAILED_PROMOTION_COOLDOWN_SECONDS="${FAILED_PROMOTION_COOLDOWN_SECONDS:-3600}"
ALLOW_UNVERIFIED_ONDEMAND="${ALLOW_UNVERIFIED_ONDEMAND:-false}"

SCANNED_STS=0
SKIPPED_STS=0
OPTIMAL_STS=0
REBALANCED_PODS=0
DEFERRED_PODS=0
FAILED_PODS=0

LEASE_HELD="false"
LEASE_HOLDER_ID=""

# Script-level outputs set by helper functions so logging streams without
# subshell capture.
LAST_CAPACITY_ZONES=""
DETECTED_PV_SCOPE="zones"
DETECTED_PV_LOCATION=""
DETECTED_PV_DISK_NAME=""
DETECTED_PV_ZONES=""
DETECTED_PV_DISK_TYPE=""

log() {
  echo "[$(date +'%Y-%m-%d %H:%M:%S')] $*"
}

resolve_lease_namespace() {
  if [[ -z "${LEASE_NAMESPACE}" ]]; then
    if [[ -r /var/run/secrets/kubernetes.io/serviceaccount/namespace ]]; then
      LEASE_NAMESPACE=$(tr -d '[:space:]' </var/run/secrets/kubernetes.io/serviceaccount/namespace 2>/dev/null || echo "")
    fi
    if [[ -z "${LEASE_NAMESPACE}" ]]; then
      LEASE_NAMESPACE="${NAMESPACE}"
    fi
  fi
}

now_microtime() {
  date -u +'%Y-%m-%dT%H:%M:%S.000000Z'
}

release_rebalancer_lease() {
  if [[ "${LEASE_HELD}" != "true" || -z "${LEASE_HOLDER_ID}" ]]; then
    return 0
  fi

  local lease_json updated_lease
  lease_json=$(kubectl get lease "${LEASE_NAME}" -n "${LEASE_NAMESPACE}" -o json 2>/dev/null || echo "")
  if [[ -z "${lease_json}" ]]; then
    return 0
  fi

  local cur_holder
  cur_holder=$(echo "${lease_json}" | jq -r '.spec.holderIdentity // empty' 2>/dev/null || echo "")
  if [[ "${cur_holder}" != "${LEASE_HOLDER_ID}" ]]; then
    return 0
  fi

  local now_iso
  now_iso=$(now_microtime)
  updated_lease=$(echo "${lease_json}" | jq -c --arg now "${now_iso}" '
    del(.spec.holderIdentity, .spec.leaseDurationSeconds)
    | .spec.renewTime = $now
  ' 2>/dev/null || echo "")
  if [[ -n "${updated_lease}" ]]; then
    if ! echo "${updated_lease}" | kubectl replace -f - >/dev/null 2>&1; then
      log "Warning: failed to release coordination Lease '${LEASE_NAMESPACE}/${LEASE_NAME}'."
    fi
  fi
  LEASE_HELD="false"
}

acquire_rebalancer_lease() {
  resolve_lease_namespace

  # Only acquire an in-cluster Lease lock during live runs inside a Kubernetes pod.
  if [[ ! -f /var/run/secrets/kubernetes.io/serviceaccount/token || "${DRY_RUN}" == "true" ]]; then
    return 0
  fi

  LEASE_HOLDER_ID="${HOSTNAME:-}"
  if [[ -z "${LEASE_HOLDER_ID}" ]]; then
    LEASE_HOLDER_ID="rebalancer-$(od -An -N4 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n' || echo "$$")"
  fi

  local now_iso now_epoch
  now_iso=$(now_microtime)
  now_epoch=$(date -u +%s)

  if kubectl create -f - >/dev/null 2>&1 <<EOF
apiVersion: coordination.k8s.io/v1
kind: Lease
metadata:
  name: ${LEASE_NAME}
  namespace: ${LEASE_NAMESPACE}
spec:
  holderIdentity: ${LEASE_HOLDER_ID}
  leaseDurationSeconds: ${LEASE_DURATION_SECONDS}
  acquireTime: ${now_iso}
  renewTime: ${now_iso}
EOF
  then
    LEASE_HELD="true"
    trap release_rebalancer_lease EXIT
    log "Acquired coordination Lease '${LEASE_NAMESPACE}/${LEASE_NAME}' (holder=${LEASE_HOLDER_ID})."
    return 0
  fi

  local lease_json
  if ! lease_json=$(kubectl get lease "${LEASE_NAME}" -n "${LEASE_NAMESPACE}" -o json 2>/dev/null); then
    log "ERROR: Failed to create or read coordination Lease '${LEASE_NAMESPACE}/${LEASE_NAME}'; failing closed."
    exit 1
  fi

  local cur_holder cur_duration renew_epoch expiry_epoch
  cur_holder=$(echo "${lease_json}" | jq -r '.spec.holderIdentity // empty' 2>/dev/null || echo "")
  cur_duration=$(echo "${lease_json}" | jq -r '.spec.leaseDurationSeconds // 0' 2>/dev/null || echo "0")
  renew_epoch=$(echo "${lease_json}" | jq -r '
    (.spec.renewTime // "")
    | if length > 0 then (sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601? // 0) else 0 end
  ' 2>/dev/null || echo "0")
  expiry_epoch=$((renew_epoch + cur_duration))

  if [[ -n "${cur_holder}" && "${cur_holder}" != "${LEASE_HOLDER_ID}" && "${expiry_epoch}" -gt "${now_epoch}" ]]; then
    local holder_alive="true" holder_out="" holder_rc=0
    holder_out=$(kubectl get pod "${cur_holder}" -n "${LEASE_NAMESPACE}" -o jsonpath='{.status.phase}' 2>&1) || holder_rc=$?
    if [[ "${holder_rc}" -eq 0 ]]; then
      if [[ "${holder_out}" == "Succeeded" || "${holder_out}" == "Failed" ]]; then
        holder_alive="false"
      fi
    elif [[ "${holder_out}" == *"NotFound"* || "${holder_out}" == *"not found"* ]]; then
      holder_alive="false"
    fi

    if [[ "${holder_alive}" == "true" ]]; then
      log "Lease '${LEASE_NAMESPACE}/${LEASE_NAME}' is actively held by '${cur_holder}' until epoch ${expiry_epoch}; exiting cleanly."
      exit 0
    fi
    log "Reclaiming stale Lease '${LEASE_NAMESPACE}/${LEASE_NAME}' from terminated holder '${cur_holder}'."
  fi

  local updated_lease
  updated_lease=$(echo "${lease_json}" | jq -c \
    --arg holder "${LEASE_HOLDER_ID}" \
    --argjson dur "${LEASE_DURATION_SECONDS}" \
    --arg now "${now_iso}" '
    .spec.holderIdentity = $holder
    | .spec.leaseDurationSeconds = $dur
    | .spec.acquireTime = $now
    | .spec.renewTime = $now
  ' 2>/dev/null || echo "")

  if [[ -z "${updated_lease}" ]]; then
    log "ERROR: Failed to construct Lease update payload for '${LEASE_NAMESPACE}/${LEASE_NAME}'."
    exit 1
  fi

  if echo "${updated_lease}" | kubectl replace -f - >/dev/null 2>&1; then
    LEASE_HELD="true"
    trap release_rebalancer_lease EXIT
    log "Claimed coordination Lease '${LEASE_NAMESPACE}/${LEASE_NAME}' (holder=${LEASE_HOLDER_ID})."
    return 0
  fi

  log "Lost Lease race on '${LEASE_NAMESPACE}/${LEASE_NAME}'; another rebalancer pod is active. Exiting."
  exit 0
}

pod_cooldown_key() {
  local ns="$1"
  local pod="$2"
  local digest=""
  if command -v sha256sum &>/dev/null; then
    digest=$(printf '%s/%s' "${ns}" "${pod}" | sha256sum | cut -c1-16)
  else
    digest=$(printf '%s-%s' "${ns}" "${pod}" | tr -cs 'a-zA-Z0-9._-' '-' | cut -c1-32)
    digest="${digest%-}"
  fi
  echo "rebalance.gke.io/cooldown-${digest}"
}

check_pod_cooldown() {
  local ns="$1"
  local pod="$2"

  if [[ "${FAILED_PROMOTION_COOLDOWN_SECONDS}" -le 0 ]]; then
    return 0
  fi

  resolve_lease_namespace
  local lease_json
  lease_json=$(kubectl get lease "${LEASE_NAME}" -n "${LEASE_NAMESPACE}" -o json 2>/dev/null || echo "")
  if [[ -z "${lease_json}" ]]; then
    return 0
  fi

  local key expiry now_epoch
  key=$(pod_cooldown_key "${ns}" "${pod}")
  expiry=$(echo "${lease_json}" | jq -r --arg k "${key}" '.metadata.annotations[$k] // empty' 2>/dev/null || echo "")
  if [[ -n "${expiry}" && "${expiry}" =~ ^[0-9]+$ ]]; then
    now_epoch=$(date -u +%s)
    if [[ "${now_epoch}" -lt "${expiry}" ]]; then
      local remaining=$((expiry - now_epoch))
      log "Deferring '${ns}/${pod}': failed-promotion cooldown active (${remaining}s remaining)."
      return 1
    fi
  fi
  return 0
}

record_pod_cooldown() {
  local ns="$1"
  local pod="$2"

  if [[ "${LEASE_HELD}" != "true" || "${FAILED_PROMOTION_COOLDOWN_SECONDS}" -le 0 ]]; then
    return 0
  fi

  resolve_lease_namespace
  local lease_json updated_lease key expiry
  lease_json=$(kubectl get lease "${LEASE_NAME}" -n "${LEASE_NAMESPACE}" -o json 2>/dev/null || echo "")
  if [[ -z "${lease_json}" ]]; then
    return 0
  fi

  key=$(pod_cooldown_key "${ns}" "${pod}")
  expiry=$(($(date -u +%s) + FAILED_PROMOTION_COOLDOWN_SECONDS))
  updated_lease=$(echo "${lease_json}" | jq -c --arg k "${key}" --arg v "${expiry}" '
    .metadata.annotations = ((.metadata.annotations // {}) + {($k): $v})
  ' 2>/dev/null || echo "")
  if [[ -n "${updated_lease}" ]]; then
    if echo "${updated_lease}" | kubectl replace -f - >/dev/null 2>&1; then
      log "Recorded ${FAILED_PROMOTION_COOLDOWN_SECONDS}s failed-promotion cooldown for '${ns}/${pod}'."
    else
      log "Warning: failed to record failed-promotion cooldown for '${ns}/${pod}' on Lease '${LEASE_NAMESPACE}/${LEASE_NAME}'."
    fi
  fi
}

clear_pod_cooldown() {
  local ns="$1"
  local pod="$2"

  if [[ "${LEASE_HELD}" != "true" ]]; then
    return 0
  fi

  resolve_lease_namespace
  local lease_json updated_lease key has_key
  lease_json=$(kubectl get lease "${LEASE_NAME}" -n "${LEASE_NAMESPACE}" -o json 2>/dev/null || echo "")
  if [[ -z "${lease_json}" ]]; then
    return 0
  fi

  key=$(pod_cooldown_key "${ns}" "${pod}")
  has_key=$(echo "${lease_json}" | jq -r --arg k "${key}" 'if .metadata.annotations[$k] != null then "true" else "false" end' 2>/dev/null || echo "false")
  if [[ "${has_key}" != "true" ]]; then
    return 0
  fi

  updated_lease=$(echo "${lease_json}" | jq -c --arg k "${key}" 'del(.metadata.annotations[$k])' 2>/dev/null || echo "")
  if [[ -n "${updated_lease}" ]]; then
    # Best-effort cooldown annotation cleanup; failures do not block successful completion.
    echo "${updated_lease}" | kubectl replace -f - >/dev/null 2>&1 || true
  fi
}

fetch_metadata() {
  local path="$1"
  local attempt=1 val=""

  if ! command -v curl &>/dev/null; then
    return 1
  fi

  while [[ "${attempt}" -le 3 ]]; do
    if val=$(curl -fsS --max-time 10 -H "Metadata-Flavor: Google" \
      "http://metadata.google.internal/computeMetadata/v1/${path}" 2>/dev/null) && [[ -n "${val}" ]]; then
      echo "${val}"
      return 0
    fi
    if [[ "${attempt}" -lt 3 ]]; then
      sleep 2
    fi
    attempt=$((attempt + 1))
  done
  return 1
}

get_project_id() {
  local project="${PROJECT_ID:-}"
  if [[ -z "${project}" ]] && command -v gcloud &>/dev/null; then
    project=$(gcloud config get-value project 2>/dev/null || echo "")
    if [[ "${project}" == "(unset)" ]]; then
      project=""
    fi
  fi
  if [[ -z "${project}" ]]; then
    project=$(fetch_metadata "project/project-id" || echo "")
  fi
  echo "${project}"
}

get_access_token() {
  local token="" raw=""
  if command -v gcloud &>/dev/null; then
    token=$(gcloud auth print-access-token 2>/dev/null || echo "")
  fi
  if [[ -z "${token}" ]]; then
    if raw=$(fetch_metadata "instance/service-accounts/default/token"); then
      token=$(echo "${raw}" | jq -r '.access_token // empty' 2>/dev/null || echo "")
    fi
  fi
  echo "${token}"
}

describe_gce_disk_type() {
  local project="$1"
  local scope="$2"
  local location="$3"
  local disk_name="$4"

  if [[ -z "${project}" || -z "${location}" || -z "${disk_name}" ]]; then
    echo ""
    return 0
  fi

  local disk_type=""
  if command -v gcloud &>/dev/null; then
    if [[ "${scope}" == "regions" ]]; then
      disk_type=$(gcloud compute disks describe "${disk_name}" \
        --region "${location}" --project "${project}" \
        --format="value(type.basename())" 2>/dev/null || echo "")
    else
      disk_type=$(gcloud compute disks describe "${disk_name}" \
        --zone "${location}" --project "${project}" \
        --format="value(type.basename())" 2>/dev/null || echo "")
    fi
  elif command -v curl &>/dev/null; then
    local token
    token=$(get_access_token)
    if [[ -n "${token}" ]]; then
      local api_url
      if [[ "${scope}" == "regions" ]]; then
        api_url="https://compute.googleapis.com/compute/v1/projects/${project}/regions/${location}/disks/${disk_name}"
      else
        api_url="https://compute.googleapis.com/compute/v1/projects/${project}/zones/${location}/disks/${disk_name}"
      fi
      disk_type=$(curl -fsS --max-time 10 \
        -H "Authorization: Bearer ${token}" \
        "${api_url}" 2>/dev/null |
        jq -r '(.type // "") | split("/") | last // empty' 2>/dev/null || echo "")
    else
      log "Warning: failed to acquire Google Cloud access token from metadata server while inspecting disk '${disk_name}'." >&2
    fi
  fi
  echo "${disk_type}"
}

ensure_snapshot_class() {
  if kubectl get volumesnapshotclass "${SNAPSHOT_CLASS}" &>/dev/null; then
    return 0
  fi

  kubectl apply -f - >/dev/null <<EOF
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshotClass
metadata:
  name: ${SNAPSHOT_CLASS}
driver: pd.csi.storage.gke.io
deletionPolicy: Delete
EOF
}

create_volume_snapshot() {
  local ns="$1"
  local snap_name="$2"
  local fallback_pvc="$3"

  kubectl create -f - <<EOF
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshot
metadata:
  name: ${snap_name}
  namespace: ${ns}
  labels:
    rebalance.gke.io/managed-by: crossgen-stateful-rebalancer
spec:
  volumeSnapshotClassName: ${SNAPSHOT_CLASS}
  source:
    persistentVolumeClaimName: ${fallback_pvc}
EOF
}

apply_hydrated_pvc() {
  local ns="$1"
  local fallback_pvc="$2"
  local app_label="$3"
  local fallback_sc="$4"
  local snap_name="$5"
  local fallback_size="$6"

  kubectl apply -f - <<EOF
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: ${fallback_pvc}
  namespace: ${ns}
  labels:
    app: ${app_label}
spec:
  storageClassName: ${fallback_sc}
  dataSource:
    name: ${snap_name}
    kind: VolumeSnapshot
    apiGroup: snapshot.storage.k8s.io
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: ${fallback_size}
EOF
}

find_pod_priority_index() {
  local cc_json="$1"
  local node_json="$2"

  local native_idx prio_count
  prio_count=$(echo "${cc_json}" | jq -r '(.spec.priorities // []) | length' 2>/dev/null || echo "")
  if [[ -z "${prio_count}" || ! "${prio_count}" =~ ^[0-9]+$ ]]; then
    return 1
  fi

  # GKE 1.33.13+ stamps the bare ccc_priority_index annotation on ComputeClass nodes.
  native_idx=$(echo "${node_json}" | jq -r '.metadata.annotations["ccc_priority_index"] // empty' 2>/dev/null || echo "")
  if [[ "${native_idx}" =~ ^[0-9]+$ ]]; then
    echo "${native_idx}"
    return 0
  elif [[ "${native_idx}" == "ccc_scale_up_anyway" || "${native_idx}" == "ccc_no_rule_matching" ]]; then
    echo "${prio_count}"
    return 0
  fi

  local node_family node_mt node_spot_label node_is_spot="false"
  node_family=$(echo "${node_json}" | jq -r '.metadata.labels["cloud.google.com/machine-family"] // empty' 2>/dev/null || echo "")
  node_mt=$(echo "${node_json}" | jq -r '.metadata.labels["node.kubernetes.io/instance-type"] // empty' 2>/dev/null || echo "")
  node_spot_label=$(echo "${node_json}" | jq -r '.metadata.labels["cloud.google.com/gke-spot"] // empty' 2>/dev/null || echo "")
  if [[ "${node_spot_label}" == "true" ]]; then
    node_is_spot="true"
  fi
  if [[ -z "${node_family}" && -n "${node_mt}" ]]; then
    node_family="${node_mt%%-*}"
  fi
  if [[ -z "${node_family}" && -z "${node_mt}" ]]; then
    return 1
  fi

  local matched_idx
  if ! matched_idx=$(echo "${cc_json}" | jq -er \
    --arg fam "${node_family}" \
    --arg mt "${node_mt}" \
    --arg is_spot "${node_is_spot}" '
    (.spec.priorities // []) as $prios
    | (
        [
          range(0; ($prios | length)) as $i
          | $prios[$i] as $p
          | select((($p.machineType // "") != "") or (($p.machineFamily // "") != ""))
          | select(
              (($p.machineType // "") == "" or $p.machineType == $mt)
              and (($p.machineFamily // "") == "" or $p.machineFamily == $fam)
              and (($p.spot // false) == ($is_spot == "true"))
            )
          | $i
        ][0]
      ) // ($prios | length)
  ' 2>/dev/null); then
    return 1
  fi
  echo "${matched_idx}"
}

parse_csi_volume_handle() {
  local pv_json="$1"
  local pv_name="$2"
  local fallback_node_zone="$3"

  local parsed
  parsed=$(echo "${pv_json}" | jq -r \
    --arg pv "${pv_name}" \
    --arg fz "${fallback_node_zone}" '
    ((.spec.csi.volumeHandle // "") | split("/")) as $parts
    | if ($parts | length) >= 6 and ($parts[2] == "zones" or $parts[2] == "regions") then
        [$parts[2], $parts[3], ($parts | last)] | join("|")
      elif ($parts | length) >= 1 and ($parts | last) != "" then
        ["zones", $fz, ($parts | last)] | join("|")
      else
        ["zones", $fz, $pv] | join("|")
      end
  ' 2>/dev/null || echo "zones|${fallback_node_zone}|${pv_name}")

  IFS='|' read -r DETECTED_PV_SCOPE DETECTED_PV_LOCATION DETECTED_PV_DISK_NAME <<<"${parsed}"
  if [[ -z "${DETECTED_PV_DISK_NAME}" ]]; then
    DETECTED_PV_DISK_NAME="${pv_name}"
  fi
}

detect_pv_disk_info() {
  local pv_name="$1"
  local fallback_node_zone="$2"
  local project="$3"

  DETECTED_PV_SCOPE="zones"
  DETECTED_PV_LOCATION="${fallback_node_zone}"
  DETECTED_PV_DISK_NAME="${pv_name}"
  DETECTED_PV_ZONES="${fallback_node_zone}"
  DETECTED_PV_DISK_TYPE=""
  if [[ -z "${pv_name}" ]]; then
    return 0
  fi

  local pv_json
  pv_json=$(kubectl get pv "${pv_name}" -o json 2>/dev/null || echo "{}")
  parse_csi_volume_handle "${pv_json}" "${pv_name}" "${fallback_node_zone}"

  local affinity_zones affinity_disk
  affinity_zones=$(echo "${pv_json}" | jq -r '
    [
      .spec.nodeAffinity.required.nodeSelectorTerms[]?.matchExpressions[]?
      | select(.key == "topology.gke.io/zone" or .key == "topology.kubernetes.io/zone")
      | .values[]?
    ] | map(select(length > 0)) | unique | join(" ")
  ' 2>/dev/null || echo "")

  if [[ -n "${affinity_zones}" ]]; then
    DETECTED_PV_ZONES="${affinity_zones}"
  elif [[ "${DETECTED_PV_SCOPE}" == "zones" && -n "${DETECTED_PV_LOCATION}" ]]; then
    DETECTED_PV_ZONES="${DETECTED_PV_LOCATION}"
  elif [[ "${DETECTED_PV_SCOPE}" == "regions" ]]; then
    DETECTED_PV_ZONES=""
  fi

  affinity_disk=$(echo "${pv_json}" | jq -r '
    [
      .spec.nodeAffinity.required.nodeSelectorTerms[]?.matchExpressions[]?
      | select(.key | startswith("disk-type.gke.io/"))
      | .key | sub("^disk-type\\.gke\\.io/"; "")
    ][0] // empty
  ' 2>/dev/null || echo "")

  if [[ -n "${affinity_disk}" ]]; then
    DETECTED_PV_DISK_TYPE="${affinity_disk}"
  elif [[ -n "${DETECTED_PV_LOCATION}" && -n "${DETECTED_PV_DISK_NAME}" ]]; then
    DETECTED_PV_DISK_TYPE=$(describe_gce_disk_type "${project}" "${DETECTED_PV_SCOPE}" "${DETECTED_PV_LOCATION}" "${DETECTED_PV_DISK_NAME}")
  fi
}

resolve_target_data_disk_type() {
  local sc_name="$1"
  local target_family="$2"

  local sc_json sc_type sc_hd_type sc_pd_type sc_pref
  sc_json=$(kubectl get sc "${sc_name}" -o json 2>/dev/null || echo "{}")
  sc_type=$(echo "${sc_json}" | jq -r '.parameters.type // empty' 2>/dev/null || echo "")
  sc_hd_type=$(echo "${sc_json}" | jq -r '.parameters["hyperdisk-type"] // "hyperdisk-balanced"' 2>/dev/null || echo "hyperdisk-balanced")
  sc_pd_type=$(echo "${sc_json}" | jq -r '.parameters["pd-type"] // "pd-balanced"' 2>/dev/null || echo "pd-balanced")
  sc_pref=$(echo "${sc_json}" | jq -r '.parameters["disk-type-preference"] // "hyperdisk-type"' 2>/dev/null || echo "hyperdisk-type")

  if [[ -n "${sc_type}" && "${sc_type}" != "dynamic" ]]; then
    echo "${sc_type}"
    return 0
  fi

  case "${target_family}" in
  c4 | c4a | c4d | n4 | n4a | n4d | h3 | h4d | x4 | m4 | a3 | a4)
    echo "${sc_hd_type}"
    ;;
  c3 | c3d | m3 | z3)
    if [[ "${sc_pref}" == "pd-type" ]]; then
      echo "${sc_pd_type}"
    else
      echo "${sc_hd_type}"
    fi
    ;;
  n2 | n2d | c2 | c2d | e2 | n1 | m2 | t2d | t2a)
    echo "${sc_pd_type}"
    ;;
  *)
    if [[ "${sc_pref}" == "pd-type" ]]; then
      echo "${sc_pd_type}"
    else
      echo "${sc_hd_type}"
    fi
    ;;
  esac
}

zones_allowed_in_capacity() {
  local pv_zones="$1"
  local capacity_zones="$2"

  if [[ -z "${pv_zones}" || -z "${capacity_zones}" ]]; then
    return 1
  fi
  if [[ "${capacity_zones}" == "*" ]]; then
    return 0
  fi

  local pv_z cap_z
  for pv_z in ${pv_zones}; do
    for cap_z in ${capacity_zones}; do
      if [[ "${cap_z}" == "${pv_z}" ]]; then
        return 0
      fi
    done
  done
  return 1
}

check_pdb_allows_disruption() {
  local ns="$1"
  local pod="$2"

  local pod_json pdb_json blocking_pdb
  if ! pod_json=$(kubectl get pod "${pod}" -n "${ns}" -o json 2>/dev/null) || [[ -z "${pod_json}" ]]; then
    log "Deferring '${ns}/${pod}': failed to read Pod object for PodDisruptionBudget check (failing closed)."
    return 1
  fi
  if ! pdb_json=$(kubectl get poddisruptionbudgets -n "${ns}" -o json 2>/dev/null) || [[ -z "${pdb_json}" ]]; then
    log "Deferring '${ns}/${pod}': failed to list PodDisruptionBudgets in namespace '${ns}' (failing closed)."
    return 1
  fi

  if ! blocking_pdb=$(jq -n -er \
    --argjson pod "${pod_json}" \
    --argjson pdbs "${pdb_json}" '
    ($pod.metadata.labels // {}) as $labels
    | def matches_selector($sel):
        if $sel == null then
          false
        else
          (
            ($sel.matchLabels // {})
            | to_entries
            | all(($labels[.key] // null) == .value)
          )
          and (
            ($sel.matchExpressions // [])
            | all(
                . as $expr
                | ($labels[$expr.key] // null) as $val
                | if $expr.operator == "In" then
                    ($val != null and (($expr.values // []) | index($val) != null))
                  elif $expr.operator == ("Not" + "In") then
                    ($val == null or (($expr.values // []) | index($val) == null))
                  elif $expr.operator == "Exists" then
                    ($val != null)
                  elif $expr.operator == "DoesNotExist" then
                    ($val == null)
                  else
                    false
                  end
              )
          )
        end;
    [
      $pdbs.items[]?
      | select(matches_selector(.spec.selector))
      | if ((.status.observedGeneration // -1) != (.metadata.generation // 0)) then
          "\(.metadata.name) (stale status: observedGeneration=\(.status.observedGeneration // -1), generation=\(.metadata.generation // 0))"
        elif ((.status.disruptionsAllowed // 0) < 1) then
          "\(.metadata.name) (disruptionsAllowed=\(.status.disruptionsAllowed // 0), currentHealthy=\(.status.currentHealthy // 0), desiredHealthy=\(.status.desiredHealthy // 0))"
        else
          empty
        end
    ][0] // ""
  ' 2>/dev/null); then
    log "Deferring '${ns}/${pod}': failed to evaluate PodDisruptionBudget rules (failing closed)."
    return 1
  fi

  if [[ -n "${blocking_pdb}" ]]; then
    log "Deferring '${ns}/${pod}': PodDisruptionBudget '${blocking_pdb}' blocks voluntary eviction."
    return 1
  fi
  return 0
}

validate_healthcheck_url() {
  local ns="$1"
  local url="$2"

  if [[ -z "${url}" ]]; then
    return 0
  fi
  if [[ "${url}" == -* || "${url}" =~ [[:space:]] ]]; then
    log "ERROR: Invalid rebalance.gke.io/healthcheck-url '${url}': leading '-' and whitespace are forbidden."
    return 1
  fi

  local ns_escaped="${ns//./\\.}"
  local re="^https?://[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*\\.${ns_escaped}\\.svc(\\.cluster\\.local)?(:([1-9][0-9]{0,4}))?(/[^[:space:]]*)?$"
  if ! [[ "${url}" =~ ${re} ]]; then
    log "ERROR: Rejected rebalance.gke.io/healthcheck-url '${url}': must match an in-namespace HTTP(S) Kubernetes service (*.${ns}.svc[.cluster.local])."
    return 1
  fi

  local port="${BASH_REMATCH[6]:-}"
  if [[ -n "${port}" ]] && ((10#${port} < 1 || 10#${port} > 65535)); then
    log "ERROR: Invalid port '${port}' in rebalance.gke.io/healthcheck-url '${url}'."
    return 1
  fi
  return 0
}

invoke_healthcheck_url() {
  local ns="$1"
  local url="$2"

  if ! validate_healthcheck_url "${ns}" "${url}"; then
    return 1
  fi

  curl -fsS \
    --globoff \
    --proto =http,https \
    --proto-redir =http,https \
    --max-redirs 0 \
    --max-time 10 \
    -- "${url}" >/dev/null
}

count_other_active_workload_pods_on_node() {
  local node="$1"
  local exclude_ns="${2:-}"
  local exclude_pod="${3:-}"

  local node_pods_json count
  if ! node_pods_json=$(kubectl get pods -A --field-selector "spec.nodeName=${node}" -o json 2>/dev/null) || [[ -z "${node_pods_json}" ]]; then
    echo "-1"
    return 1
  fi

  if ! count=$(echo "${node_pods_json}" | jq -er \
    --arg ens "${exclude_ns}" \
    --arg epod "${exclude_pod}" '
    [
      .items[]?
      | select(.metadata.namespace != "kube-system"
          and .metadata.namespace != "kube-public"
          and .metadata.namespace != "kube-node-lease"
          and .metadata.namespace != "gke-gmp-system"
          and (.metadata.namespace | startswith("gke-managed-") | not))
      | select(.status.phase != "Succeeded" and .status.phase != "Failed")
      | select(($ens == "" and $epod == "") or (.metadata.namespace != $ens or .metadata.name != $epod))
    ] | length
  ' 2>/dev/null); then
    echo "-1"
    return 1
  fi
  echo "${count}"
}

default_spot_sample_type() {
  local family="$1"
  case "${family}" in
  h3)
    echo "h3-standard-88"
    ;;
  h4d)
    echo "h4d-highmem-192"
    ;;
  m4)
    echo "m4-ultramem-56"
    ;;
  x4)
    echo "x4-megamem-960-metal"
    ;;
  a3)
    echo "a3-highgpu-8g"
    ;;
  a4)
    echo "a4-highgpu-8g"
    ;;
  *)
    echo "${family}-standard-4"
    ;;
  esac
}

check_target_capacity() {
  local project="$1"
  local region="$2"
  local zone="$3"
  local cc_name="$4"
  local cc_json="$5"
  local priority_idx="$6"
  local target_family="$7"
  local target_mt="$8"
  local target_min_cores="$9"
  local target_min_mem_gb="${10}"
  local res_affinity="${11}"
  local res_specific_json="${12}"
  local target_spot="${13}"

  LAST_CAPACITY_ZONES=""

  log "Checking Priority ${priority_idx} (${target_mt:-${target_family}}) in ${zone:-${region}} (affinity=${res_affinity:-none}, minCores=${target_min_cores}, minMemoryGb=${target_min_mem_gb}, spot=${target_spot})..."

  # 1. Reservation-backed tier (AnyThenFail / Specific)
  if [[ "${res_affinity}" == "AnyThenFail" || "${res_affinity}" == "Specific" ]]; then
    if [[ -z "${project}" ]]; then
      log "Warning: Google Cloud project ID unavailable; cannot verify reservation slots."
      return 1
    fi

    local res_json="[]"
    if command -v gcloud &>/dev/null; then
      local res_filter="zone~/${region}-[a-z]$ AND status=READY"
      if [[ -n "${zone}" ]]; then
        res_filter="zone~/${zone}$ AND status=READY"
      fi
      if ! res_json=$(gcloud compute reservations list --project "${project}" \
        --filter="${res_filter}" --format="json" 2>/dev/null); then
        log "Warning: gcloud compute reservations list failed for Priority ${priority_idx}."
        return 1
      fi
    elif command -v curl &>/dev/null; then
      local token
      token=$(get_access_token)
      if [[ -z "${token}" ]]; then
        log "Warning: failed to acquire Google Cloud access token from metadata server; cannot query reservations for Priority ${priority_idx}."
        return 1
      fi
      if [[ -n "${zone}" ]]; then
        if ! res_json=$(curl -fsS --max-time 10 \
          -H "Authorization: Bearer ${token}" \
          "https://compute.googleapis.com/compute/v1/projects/${project}/zones/${zone}/reservations" 2>/dev/null |
          jq -c '[.items[]? | select(.status == "READY")]' 2>/dev/null); then
          log "Warning: Compute Engine zonal reservations query failed for Priority ${priority_idx}."
          return 1
        fi
      elif [[ -n "${region}" ]]; then
        if ! res_json=$(curl -fsS --max-time 10 \
          -H "Authorization: Bearer ${token}" \
          "https://compute.googleapis.com/compute/v1/projects/${project}/aggregated/reservations" 2>/dev/null |
          jq -c --arg reg "${region}" '[.items | to_entries[]? | select(.key | startswith("zones/" + $reg + "-")) | .value.reservations[]? | select(.status == "READY")]' 2>/dev/null); then
          log "Warning: Compute Engine aggregated reservations query failed for Priority ${priority_idx}."
          return 1
        fi
      fi
    else
      log "Warning: neither gcloud nor curl is available; cannot verify reservations."
      return 1
    fi

    local res_summary free_slots free_zones
    res_summary=$(echo "${res_json}" | jq -r \
      --arg fam "${target_family}" \
      --arg exact_mt "${target_mt}" \
      --argjson min_cores "${target_min_cores}" \
      --argjson min_mem "${target_min_mem_gb}" \
      --arg aff "${res_affinity}" \
      --argjson specific_specs "${res_specific_json}" '
      def shape_ok($mt):
        if $exact_mt != "" then
          $mt == $exact_mt
        elif ($mt | startswith($fam + "-")) | not then
          false
        else
          (
            ($mt | capture("^[a-z0-9]+-custom-(?<vcpu>[0-9]+)-(?<mem_mb>[0-9]+)")? // null) as $cust
            | ($mt | capture("^(?<series>[a-z0-9]+)-(?<tier>standard|highcpu|highmem|megamem|ultramem)-(?<vcpu>[0-9]+)")? // null) as $std
            | if $cust != null then
                (($cust.vcpu | tonumber) >= $min_cores)
                and ((($cust.mem_mb | tonumber) / 1024) >= $min_mem)
              elif $std != null then
                ($std.vcpu | tonumber) as $vcpu
                | (
                    if $std.series == "c4" then
                      if $std.tier == "highcpu" then ($vcpu * 2)
                      elif $std.tier == "standard" then (if $vcpu == 2 then 7 else ($vcpu * 3.75) end)
                      elif $std.tier == "highmem" then (if $vcpu == 2 then 15 else ($vcpu * 7.75) end)
                      else ($vcpu * 4) end
                    elif $std.series == "c4d" then
                      if $std.tier == "highcpu" then (if $vcpu == 2 then 3 elif $vcpu == 4 then 7 else ($vcpu * 1.875) end)
                      elif $std.tier == "standard" then (if $vcpu == 2 then 7 elif $vcpu == 4 then 15 else ($vcpu * 3.875) end)
                      elif $std.tier == "highmem" then (if $vcpu == 2 then 15 elif $vcpu == 4 then 31 else ($vcpu * 7.875) end)
                      else ($vcpu * 4) end
                    else
                      $vcpu * (
                        if $std.tier == "highcpu" then 2
                        elif $std.tier == "standard" then 4
                        elif $std.tier == "highmem" then 8
                        elif $std.tier == "megamem" then 14
                        elif $std.tier == "ultramem" then 24
                        else 4 end
                      )
                    end
                  ) as $mem_gb
                | ($vcpu >= $min_cores) and ($mem_gb >= $min_mem)
              else
                true
              end
          )
        end;

      def res_match:
        (.name // "") as $res_name
        | ((.zone // "") | split("/") | last) as $res_zone
        | if $aff == "Specific" then
            ((.specificReservationRequired // false) == true)
            and (
              ($specific_specs | length) == 0
              or any(
                $specific_specs[];
                .name == $res_name
                and ((.zones | length) == 0 or (.zones | index($res_zone) != null))
              )
            )
          else
            (.specificReservationRequired // false) == false
          end;

      [
        .[]?
        | select(shape_ok(.specificReservation.instanceProperties.machineType // ""))
        | select(res_match)
        | (((.specificReservation.count // 0 | tonumber) - (.specificReservation.inUseCount // 0 | tonumber))) as $free
        | select($free > 0)
        | {zone: ((.zone // "") | split("/") | last), free: $free}
      ] as $matches
      | [
          (($matches | map(.free) | add) // 0 | tostring),
          (($matches | map(.zone) | map(select(length > 0)) | unique | join(" ")))
        ]
      | join("|")
    ' 2>/dev/null || echo "0|")

    IFS='|' read -r free_slots free_zones <<<"${res_summary}"
    free_slots="${free_slots:-0}"

    log "Available free reserved ${target_mt:-${target_family}} slots in ${zone:-${region}}: ${free_slots} (zones=${free_zones:-none})"
    if [[ "${free_slots}" -lt 1 ]]; then
      log "No free reserved ${target_mt:-${target_family}} capacity available (affinity=${res_affinity})."
      return 1
    fi
    LAST_CAPACITY_ZONES="${free_zones:-${zone:-*}}"
    return 0
  fi

  # 2. Spot tier — query GA Compute Engine v1 Capacity Advisory API
  if [[ "${target_spot}" == "true" ]]; then
    if [[ -z "${project}" ]] || ! command -v curl &>/dev/null; then
      log "Warning: Google Cloud project ID or curl unavailable; cannot query Spot Capacity Advisor for Priority ${priority_idx}."
      return 1
    fi
    local token
    token=$(get_access_token)
    if [[ -z "${token}" ]]; then
      log "Warning: failed to acquire Google Cloud access token from metadata server; cannot query Spot Capacity Advisor for Priority ${priority_idx}."
      return 1
    fi

    local sample_type
    if [[ -n "${target_mt}" ]]; then
      sample_type="${target_mt}"
    else
      sample_type=$(default_spot_sample_type "${target_family}")
    fi

    local api_url payload advice_json obtainability shard_zones
    api_url="https://compute.googleapis.com/compute/v1/projects/${project}/regions/${region}/advice/capacity"
    payload=$(jq -nc \
      --arg zone "${zone}" \
      --arg mt "${sample_type}" '
      {
        distributionPolicy: (
          if $zone != "" then
            {targetShape: "ANY_SINGLE_ZONE", zones: [{zone: ("zones/" + $zone)}]}
          else
            {targetShape: "ANY_SINGLE_ZONE"}
          end
        ),
        instanceFlexibilityPolicy: {
          instanceSelections: {
            s1: {machineTypes: [$mt]}
          }
        },
        instanceProperties: {
          scheduling: {provisioningModel: "SPOT"}
        },
        size: 1
      }')

    if ! advice_json=$(curl -fsS --max-time 10 -X POST \
      -H "Authorization: Bearer ${token}" \
      -H "Content-Type: application/json" \
      "${api_url}" -d "${payload}" 2>/dev/null); then
      log "Warning: Spot Capacity Advisor query failed for Priority ${priority_idx}."
      return 1
    fi

    obtainability=$(echo "${advice_json}" | jq -r '.recommendations[0].scores.obtainability // "0"' 2>/dev/null || echo "0")
    shard_zones=$(echo "${advice_json}" | jq -r '[.recommendations[0].shards[]?.zone | split("/") | last | select(length > 0)] | unique | join(" ")' 2>/dev/null || echo "")

    log "Priority ${priority_idx} Spot family ${target_family} (${sample_type}) obtainability score: ${obtainability} (min=${MIN_SPOT_OBTAINABILITY}, zones=${shard_zones:-none})"
    if ! awk -v s="${obtainability}" -v m="${MIN_SPOT_OBTAINABILITY}" 'BEGIN { exit !(s + 0 >= m + 0) }'; then
      log "Spot obtainability ${obtainability} is below MIN_SPOT_OBTAINABILITY=${MIN_SPOT_OBTAINABILITY}; skipping Priority ${priority_idx}."
      return 1
    fi
    LAST_CAPACITY_ZONES="${shard_zones:-${zone:-*}}"
    return 0
  fi

  # 3. On-Demand tier — inspect ComputeClass ProvisioningSuspended and ProvisioningConstrained conditions
  local status_count
  status_count=$(echo "${cc_json}" | jq -r '(.status.priorityStatuses // []) | length' 2>/dev/null || echo "0")
  if [[ "${status_count}" -eq 0 && "${ALLOW_UNVERIFIED_ONDEMAND}" != "true" ]]; then
    log "ComputeClass '${cc_name}' has no status.priorityStatuses yet (requires GKE 1.36.4+); deferring On-Demand Priority ${priority_idx} (set ALLOW_UNVERIFIED_ONDEMAND=true to override)."
    return 1
  fi

  local blocking_cond
  blocking_cond=$(echo "${cc_json}" | jq -r --argjson idx "${priority_idx}" '
    (.spec.priorities[$idx].identifier // ($idx | tostring)) as $rule_id
    | [
        .status.priorityStatuses[]?
        | select(.identifier == $rule_id or .identifier == ($idx | tostring))
        | .conditions[]?
        | select((.type == "ProvisioningSuspended" or .type == "ProvisioningConstrained") and .status == "True")
        | "\(.type): \(.message // "constrained")"
      ][0] // empty
  ' 2>/dev/null || echo "")

  if [[ -n "${blocking_cond}" ]]; then
    log "ComputeClass '${cc_name}' Priority ${priority_idx} is unavailable (${blocking_cond})."
    return 1
  fi
  LAST_CAPACITY_ZONES="${zone:-*}"
  return 0
}

preflight_rebalance_pod() {
  local ns="$1"
  local sts="$2"
  local orig_replicas="$3"
  local fallback_pod="$4"
  local fallback_node="$5"
  local healthcheck_url="$6"

  local fallback_ordinal="${fallback_pod##*-}"
  if ! [[ "${fallback_ordinal}" =~ ^[0-9]+$ ]]; then
    log "Error: Could not parse StatefulSet ordinal from pod '${fallback_pod}'."
    return 1
  fi

  local current_replicas
  if ! current_replicas=$(kubectl get statefulset "${sts}" -n "${ns}" \
    -o jsonpath='{.spec.replicas}' 2>/dev/null) || ! [[ "${current_replicas}" =~ ^[0-9]+$ ]]; then
    log "ERROR: Failed to read current replicas for StatefulSet '${ns}/${sts}'."
    return 1
  fi

  if [[ "${current_replicas}" -ne "${orig_replicas}" ]]; then
    log "Deferring '${ns}/${fallback_pod}': StatefulSet replicas changed (${orig_replicas} -> ${current_replicas}) during scan."
    return 2
  fi

  # Scaling a StatefulSet down to fallback_ordinal only safely recycles the
  # highest-ordinal replica. Defer intermediate ordinals to avoid disrupting
  # healthy higher-ordinal pods (and risking quorum loss).
  if [[ "${fallback_ordinal}" -ne $((current_replicas - 1)) ]]; then
    log "Deferring '${ns}/${fallback_pod}': ordinal ${fallback_ordinal} is not the highest replica (current replicas=${current_replicas}); scaling down would disrupt higher-ordinal pods."
    return 2
  fi

  if ! check_pod_cooldown "${ns}" "${fallback_pod}"; then
    return 2
  fi

  local other_active_pods
  if ! other_active_pods=$(count_other_active_workload_pods_on_node "${fallback_node}" "${ns}" "${fallback_pod}"); then
    log "ERROR: Failed to inspect active workload pods on fallback node '${fallback_node}'; deferring '${ns}/${fallback_pod}'."
    return 1
  fi
  if [[ "${other_active_pods}" -gt 0 ]]; then
    log "Deferring '${ns}/${fallback_pod}': ${other_active_pods} other active non-system pod(s) share fallback node '${fallback_node}'."
    return 2
  fi

  if [[ "${CHECK_PDB}" == "true" ]]; then
    if ! check_pdb_allows_disruption "${ns}" "${fallback_pod}"; then
      return 2
    fi
  fi

  if [[ -n "${healthcheck_url}" ]]; then
    if ! validate_healthcheck_url "${ns}" "${healthcheck_url}"; then
      return 1
    fi
  fi
  return 0
}

rebalance_pod() {
  local ns="$1"
  local sts="$2"
  local orig_replicas="$3"
  local app_label="$4"
  local cc_json="$5"
  local current_k="$6"
  local target_idx="$7"
  local target_family="$8"
  local target_data_disk_type="$9"
  local rebalance_mode="${10}"
  local healthcheck_url="${11}"
  local fallback_pod="${12}"
  local fallback_node="${13}"
  local fallback_family="${14}"
  local fallback_pvc="${15}"
  local fallback_sc="${16}"
  local fallback_size="${17}"
  local fallback_zone="${18}"
  local project="${19}"

  local preflight_rc=0
  preflight_rebalance_pod "${ns}" "${sts}" "${orig_replicas}" "${fallback_pod}" "${fallback_node}" "${healthcheck_url}" || preflight_rc=$?
  if [[ "${preflight_rc}" -ne 0 ]]; then
    return "${preflight_rc}"
  fi

  local fallback_ordinal="${fallback_pod##*-}"
  local quiesce_replicas="${fallback_ordinal}"

  if [[ -n "${healthcheck_url}" ]]; then
    log "Running pre-quiesce health check '${healthcheck_url}' for '${ns}/${fallback_pod}'..."
    if ! invoke_healthcheck_url "${ns}" "${healthcheck_url}"; then
      log "Pre-quiesce health check failed for '${ns}/${fallback_pod}'; aborting rebalance for this replica."
      return 1
    fi
  fi

  if [[ -n "${PRE_QUIESCE_CMD}" ]]; then
    log "Running PRE_QUIESCE_CMD safety hook for '${ns}/${fallback_pod}'..."
    if ! NAMESPACE="${ns}" STATEFULSET="${sts}" FALLBACK_POD="${fallback_pod}" \
      FALLBACK_PVC="${fallback_pvc}" TARGET_FAMILY="${target_family}" \
      REBALANCE_MODE="${rebalance_mode}" bash -c "${PRE_QUIESCE_CMD}"; then
      log "PRE_QUIESCE_CMD failed for '${ns}/${fallback_pod}'; aborting rebalance for this replica."
      return 1
    fi
  fi

  # Keep VolumeSnapshot name <= 63 chars (DNS-1123) and unique per run.
  local rand_hex snap_suffix max_prefix pvc_prefix snap_name
  rand_hex=$(od -An -N2 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n' || printf '%04x' "$((RANDOM % 65536))")
  snap_suffix="-r-$(date -u +%s)-${rand_hex}"
  max_prefix=$((63 - ${#snap_suffix}))
  pvc_prefix="${fallback_pvc:0:${max_prefix}}"
  pvc_prefix="${pvc_prefix%-}"
  snap_name="${pvc_prefix}${snap_suffix}"

  # Step A: Quiesce the fallback pod first so the volume unmounts cleanly and
  # receives no writes before snapshot or node handoff.
  log "Step A: Quiescing '${ns}/${fallback_pod}' (scaling ${sts} to ${quiesce_replicas}) using mode=${rebalance_mode}..."
  if ! kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${quiesce_replicas}"; then
    log "ERROR: Failed to scale StatefulSet '${ns}/${sts}' to ${quiesce_replicas}."
    return 1
  fi
  if ! kubectl wait --namespace "${ns}" \
    --for=delete "pod/${fallback_pod}" \
    --timeout=120s; then
    log "ERROR: Timed out waiting for '${ns}/${fallback_pod}' deletion; restoring replicas to ${orig_replicas}."
    # Best-effort restore on failure so the caller receives the primary exit code.
    kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}" || true
    return 1
  fi

  if [[ "${rebalance_mode}" == "snapshot-hydration" ]]; then
    # Step B: Snapshot the cleanly unmounted PVC and confirm ReadyToUse BEFORE
    # deleting the live PVC. Every step is explicitly guarded because Bash
    # disables errexit inside functions whose exit code is checked by callers.
    log "Step B: Ensuring VolumeSnapshotClass '${SNAPSHOT_CLASS}' exists and snapshotting unmounted PVC '${ns}/${fallback_pvc}'..."
    if ! ensure_snapshot_class; then
      log "ERROR: Failed to verify or create VolumeSnapshotClass '${SNAPSHOT_CLASS}'; preserving PVC '${fallback_pvc}' and restoring replicas to ${orig_replicas}."
      # Best-effort restore so the live PVC remains attached on error.
      kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}" || true
      return 1
    fi
    if ! create_volume_snapshot "${ns}" "${snap_name}" "${fallback_pvc}"; then
      log "ERROR: Failed to create VolumeSnapshot '${ns}/${snap_name}'; preserving PVC '${fallback_pvc}' and restoring replicas to ${orig_replicas}."
      # Best-effort restore so the live PVC remains attached on error.
      kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}" || true
      return 1
    fi

    log "Waiting for VolumeSnapshot '${ns}/${snap_name}' to become ReadyToUse..."
    if ! kubectl wait --namespace "${ns}" \
      --for=jsonpath='{.status.readyToUse}'=true \
      "volumesnapshot/${snap_name}" \
      --timeout=180s; then
      log "ERROR: VolumeSnapshot '${ns}/${snap_name}' did not become ReadyToUse; preserving live PVC '${fallback_pvc}' and restoring replicas to ${orig_replicas}."
      # Best-effort restore so the live PVC remains attached on error.
      kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}" || true
      return 1
    fi

    log "Snapshot '${ns}/${snap_name}' is ReadyToUse. Deleting fallback PVC '${ns}/${fallback_pvc}'..."
    if ! kubectl delete pvc "${fallback_pvc}" -n "${ns}" --wait=true; then
      log "ERROR: Failed to delete fallback PVC '${ns}/${fallback_pvc}'; VolumeSnapshot '${ns}/${snap_name}' is preserved."
      return 1
    fi
  else
    log "Step B: Same disk family (${target_data_disk_type}) and compatible zone (${fallback_zone}); skipping CSI VolumeSnapshot and PVC deletion."
  fi

  # Step C: Wait for fallback node removal only if no active non-system pods remain on it
  local remaining_pods
  if ! remaining_pods=$(count_other_active_workload_pods_on_node "${fallback_node}" "" ""); then
    log "ERROR: Failed to inspect remaining pods on fallback node '${fallback_node}'; preserving any VolumeSnapshot '${ns}/${snap_name}'."
    if [[ "${rebalance_mode}" == "same-storage-reattach" ]]; then
      # Best-effort restore because the original PVC was kept intact.
      kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}" || true
    fi
    return 1
  fi

  if [[ "${remaining_pods}" -eq 0 ]]; then
    log "Step C: Waiting up to ${NODE_DELETE_TIMEOUT}s for idle fallback ${fallback_family} node '${fallback_node}' to scale down..."
    # Best-effort drain: immediately drains on GKE Standard when node-patch RBAC
    # is granted, whereas GKE Autopilot Warden rejects node drain/cordon and
    # removes idle nodes automatically through Cluster Autoscaler scale-down.
    kubectl drain "${fallback_node}" --delete-emptydir-data --ignore-daemonsets --force 2>/dev/null || true
    if ! kubectl wait --for=delete "node/${fallback_node}" --timeout="${NODE_DELETE_TIMEOUT}s"; then
      if [[ "${rebalance_mode}" == "same-storage-reattach" ]]; then
        log "ERROR: Timed out waiting for fallback node '${fallback_node}' deletion; restoring replicas to ${orig_replicas}."
        # Best-effort restore because the original PVC was kept intact.
        kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}" || true
      else
        log "ERROR: Timed out waiting for fallback node '${fallback_node}' deletion; aborting to avoid rescheduling onto '${fallback_family}'. VolumeSnapshot '${ns}/${snap_name}' is preserved for recovery."
      fi
      return 1
    fi
  else
    log "Step C: Skipping node deletion wait; ${remaining_pods} active non-system pod(s) remain on '${fallback_node}'."
  fi

  if [[ "${rebalance_mode}" == "snapshot-hydration" ]]; then
    log "Step D: Recreating '${ns}/${fallback_pvc}' (${fallback_sc}, ${fallback_size}) hydrated from VolumeSnapshot '${snap_name}'..."
    if ! apply_hydrated_pvc "${ns}" "${fallback_pvc}" "${app_label}" "${fallback_sc}" "${snap_name}" "${fallback_size}"; then
      log "ERROR: Failed to recreate PVC '${ns}/${fallback_pvc}'; VolumeSnapshot '${ns}/${snap_name}' is preserved."
      return 1
    fi
  fi

  log "Step E: Scaling '${ns}/${sts}' back to ${orig_replicas} and waiting for '${fallback_pod}' on Priority ${target_idx} ('${target_family}')..."
  if ! kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}"; then
    log "ERROR: Failed to scale StatefulSet '${ns}/${sts}' back to ${orig_replicas}; any VolumeSnapshot '${ns}/${snap_name}' is preserved."
    return 1
  fi
  if ! kubectl wait --namespace "${ns}" \
    --for=condition=Ready "pod/${fallback_pod}" \
    --timeout="${POD_READY_TIMEOUT}s"; then
    log "ERROR: Timed out waiting for '${ns}/${fallback_pod}' to become Ready; any VolumeSnapshot '${ns}/${snap_name}' is preserved."
    return 1
  fi

  local new_node new_node_json new_zone new_family new_instance_type new_boot_disk new_pv new_pv_json new_disk_type="" new_k
  new_node=$(kubectl get pod "${fallback_pod}" -n "${ns}" -o jsonpath='{.spec.nodeName}')
  new_node_json=$(kubectl get node "${new_node}" -o json 2>/dev/null || echo "{}")
  new_zone=$(echo "${new_node_json}" | jq -r '.metadata.labels["topology.kubernetes.io/zone"] // empty' 2>/dev/null || echo "")
  if [[ -z "${new_zone}" ]]; then
    new_zone="${fallback_zone}"
  fi
  new_family=$(echo "${new_node_json}" | jq -r '.metadata.labels["cloud.google.com/machine-family"] // empty' 2>/dev/null || echo "")
  new_instance_type=$(echo "${new_node_json}" | jq -r '.metadata.labels["node.kubernetes.io/instance-type"] // empty' 2>/dev/null || echo "")
  new_boot_disk=$(echo "${new_node_json}" | jq -r '.metadata.labels["cloud.google.com/gke-boot-disk"] // empty' 2>/dev/null || echo "")
  if [[ -z "${new_family}" && -n "${new_instance_type}" ]]; then
    new_family="${new_instance_type%%-*}"
  fi
  new_pv=$(kubectl get pvc "${fallback_pvc}" -n "${ns}" -o jsonpath='{.spec.volumeName}')
  new_pv_json=$(kubectl get pv "${new_pv}" -o json 2>/dev/null || echo "{}")
  parse_csi_volume_handle "${new_pv_json}" "${new_pv}" "${new_zone}"
  new_disk_type=$(describe_gce_disk_type "${project}" "${DETECTED_PV_SCOPE}" "${DETECTED_PV_LOCATION}" "${DETECTED_PV_DISK_NAME}")

  if ! new_k=$(find_pod_priority_index "${cc_json}" "${new_node_json}"); then
    log "ERROR: Could not classify new priority tier for '${ns}/${fallback_pod}' on node '${new_node}'; preserving any VolumeSnapshot '${ns}/${snap_name}'."
    return 1
  fi

  # Verify priority improvement BEFORE deleting any backup snapshot.
  if [[ "${new_k}" -ge "${current_k}" ]]; then
    record_pod_cooldown "${ns}" "${fallback_pod}"
    log "ERROR: Pod '${ns}/${fallback_pod}' rescheduled onto Priority ${new_k} ('${new_family}'), which did not improve on Priority ${current_k} ('${fallback_family}'); preserving any VolumeSnapshot '${ns}/${snap_name}'."
    return 1
  fi

  if [[ -n "${healthcheck_url}" ]]; then
    log "Running post-rebalance health check '${healthcheck_url}' for '${ns}/${fallback_pod}'..."
    if ! invoke_healthcheck_url "${ns}" "${healthcheck_url}"; then
      log "ERROR: Post-rebalance health check failed for '${ns}/${fallback_pod}'; preserving any VolumeSnapshot '${ns}/${snap_name}'."
      return 1
    fi
  fi

  if [[ -n "${POST_REBALANCE_CMD}" ]]; then
    log "Running POST_REBALANCE_CMD convergence hook for '${ns}/${fallback_pod}'..."
    if ! NAMESPACE="${ns}" STATEFULSET="${sts}" FALLBACK_POD="${fallback_pod}" \
      FALLBACK_PVC="${fallback_pvc}" NEW_NODE="${new_node}" NEW_FAMILY="${new_family}" \
      REBALANCE_MODE="${rebalance_mode}" bash -c "${POST_REBALANCE_CMD}"; then
      log "ERROR: POST_REBALANCE_CMD failed for '${ns}/${fallback_pod}'; preserving any VolumeSnapshot '${ns}/${snap_name}'."
      return 1
    fi
  fi

  clear_pod_cooldown "${ns}" "${fallback_pod}"

  if [[ "${rebalance_mode}" == "snapshot-hydration" && "${CLEANUP_SNAPSHOT}" == "true" ]]; then
    kubectl delete volumesnapshot "${snap_name}" -n "${ns}" --ignore-not-found
  fi

  log "Rebalance complete for '${ns}/${fallback_pod}' (mode=${rebalance_mode}):"
  log "  Pod:      ${fallback_pod} (${fallback_family} [P${current_k}] -> ${new_family} / ${new_instance_type} [P${new_k}])"
  log "  Node:     ${new_node} (${new_zone:-unknown}, bootDisk=${new_boot_disk:-unknown})"
  log "  Volume:   ${fallback_pvc} -> ${new_pv} (diskType=${new_disk_type:-${target_data_disk_type}})"
  if [[ "${rebalance_mode}" == "snapshot-hydration" ]]; then
    log "  Snapshot: ${snap_name}"
  fi
  return 0
}

reconcile_statefulset() {
  local ns="$1"
  local sts="$2"
  local project="$3"

  SCANNED_STS=$((SCANNED_STS + 1))

  local sts_json
  sts_json=$(kubectl get statefulset "${sts}" -n "${ns}" -o json 2>/dev/null || echo "{}")

  if [[ -n "${OPT_IN_ANNOTATION}" ]]; then
    local opt_key opt_expected actual_val
    if [[ "${OPT_IN_ANNOTATION}" == *=* ]]; then
      opt_key="${OPT_IN_ANNOTATION%%=*}"
      opt_expected="${OPT_IN_ANNOTATION#*=}"
      actual_val=$(echo "${sts_json}" | jq -r --arg k "${opt_key}" '.metadata.annotations[$k] // empty' 2>/dev/null || echo "")
      if [[ "${actual_val}" != "${opt_expected}" ]]; then
        log "Skipping '${ns}/${sts}': annotation '${opt_key}' != '${opt_expected}'."
        SKIPPED_STS=$((SKIPPED_STS + 1))
        return 0
      fi
    else
      opt_key="${OPT_IN_ANNOTATION}"
      actual_val=$(echo "${sts_json}" | jq -r --arg k "${opt_key}" '.metadata.annotations[$k] // empty' 2>/dev/null || echo "")
      if [[ -z "${actual_val}" ]]; then
        log "Skipping '${ns}/${sts}': annotation '${opt_key}' is missing or empty."
        SKIPPED_STS=$((SKIPPED_STS + 1))
        return 0
      fi
    fi
  fi

  local orig_replicas
  orig_replicas=$(echo "${sts_json}" | jq -r '.spec.replicas // 0' 2>/dev/null || echo "0")
  log "Inspecting StatefulSet '${ns}/${sts}' (replicas=${orig_replicas})..."

  # Extract referenced ComputeClass from pod nodeSelector or annotations
  local cc_name
  cc_name=$(echo "${sts_json}" | jq -r '
    .spec.template.spec.nodeSelector["cloud.google.com/compute-class"]
    // .spec.template.metadata.annotations["computeclass.gke.io/name"]
    // .spec.template.metadata.annotations["cloud.google.com/compute-class"]
    // empty
  ' 2>/dev/null || echo "")

  if [[ -z "${cc_name}" ]]; then
    log "Skipping '${ns}/${sts}': no ComputeClass nodeSelector or annotation found."
    SKIPPED_STS=$((SKIPPED_STS + 1))
    return 0
  fi

  local cc_json prio_count
  cc_json=$(kubectl get computeclass "${cc_name}" -o json 2>/dev/null || echo "{}")
  prio_count=$(echo "${cc_json}" | jq -r '(.spec.priorities // []) | length' 2>/dev/null || echo "0")
  if [[ "${prio_count}" -lt 2 ]]; then
    log "Skipping '${ns}/${sts}': ComputeClass '${cc_name}' defines ${prio_count} priority tier(s)."
    SKIPPED_STS=$((SKIPPED_STS + 1))
    return 0
  fi

  local app_label pinned_zone healthcheck_url
  app_label=$(echo "${sts_json}" | jq -r --arg fallback "${sts}" '.spec.template.metadata.labels.app // $fallback' 2>/dev/null || echo "${sts}")
  pinned_zone=$(echo "${sts_json}" | jq -r '.spec.template.spec.nodeSelector["topology.kubernetes.io/zone"] // empty' 2>/dev/null || echo "")
  healthcheck_url=$(echo "${sts_json}" | jq -r '.metadata.annotations["rebalance.gke.io/healthcheck-url"] // empty' 2>/dev/null || echo "")

  # Inspect StatefulSet pods (highest ordinal first) and match current priority k
  local fallback_entries=()
  local unclassified_pods=0
  while IFS='|' read -r pod node pvc_count pvc_csv; do
    [[ -z "${pod}" || -z "${node}" ]] && continue
    local node_json node_family node_mt current_k
    node_json=$(kubectl get node "${node}" -o json 2>/dev/null || echo "{}")
    node_family=$(echo "${node_json}" | jq -r '.metadata.labels["cloud.google.com/machine-family"] // empty' 2>/dev/null || echo "")
    node_mt=$(echo "${node_json}" | jq -r '.metadata.labels["node.kubernetes.io/instance-type"] // empty' 2>/dev/null || echo "")
    if [[ -z "${node_family}" && -n "${node_mt}" ]]; then
      node_family="${node_mt%%-*}"
    fi

    if ! current_k=$(find_pod_priority_index "${cc_json}" "${node_json}"); then
      log "Warning: Could not classify priority tier for pod '${ns}/${pod}' on node '${node}'; deferring."
      unclassified_pods=$((unclassified_pods + 1))
      DEFERRED_PODS=$((DEFERRED_PODS + 1))
      continue
    fi
    if [[ "${current_k}" -gt 0 ]]; then
      fallback_entries+=("${pod}|${node}|${node_family:-unknown}|${current_k}|${pvc_count}|${pvc_csv}")
    fi
  done < <(kubectl get pods -n "${ns}" -o json 2>/dev/null |
    jq -r --arg sts "${sts}" '
      .items
      | map(
          select(.metadata.ownerReferences[]? | .kind == "StatefulSet" and .name == $sts)
          | select(.spec.nodeName != null and .spec.nodeName != "")
        )
      | sort_by((.metadata.name | split("-") | last | tonumber?) // 0)
      | reverse
      | .[]
      | ([.spec.volumes[]? | select(.persistentVolumeClaim != null) | .persistentVolumeClaim.claimName] | unique) as $pvcs
      | [
          .metadata.name,
          .spec.nodeName,
          ($pvcs | length | tostring),
          ($pvcs | join(","))
        ]
      | join("|")
    ')

  if [[ "${#fallback_entries[@]}" -eq 0 ]]; then
    if [[ "${unclassified_pods}" -gt 0 ]]; then
      log "Skipping optimal status for '${ns}/${sts}': ${unclassified_pods} pod(s) could not be classified."
    else
      log "All pods in '${ns}/${sts}' are running on ComputeClass '${cc_name}' Priority 0."
      OPTIMAL_STS=$((OPTIMAL_STS + 1))
    fi
    return 0
  fi

  for entry in "${fallback_entries[@]}"; do
    if [[ "${MAX_REBALANCES_PER_RUN}" -gt 0 && "${REBALANCED_PODS}" -ge "${MAX_REBALANCES_PER_RUN}" ]]; then
      log "Reached MAX_REBALANCES_PER_RUN=${MAX_REBALANCES_PER_RUN}; skipping remaining fallback pods."
      break
    fi

    local pod node node_family current_k pvc_count pvc_csv pvc
    IFS='|' read -r pod node node_family current_k pvc_count pvc_csv <<<"${entry}"

    if [[ "${pvc_count}" -eq 0 ]]; then
      log "Skipping pod '${ns}/${pod}' on ${node_family}: no attached PersistentVolumeClaim (stateless pods migrate using ComputeClass activeMigration)."
      continue
    fi
    if [[ "${pvc_count}" -gt 1 ]]; then
      log "Deferring pod '${ns}/${pod}' on ${node_family}: multi-PVC StatefulSet pods (${pvc_csv}) are not supported by single-PVC rebalancing."
      DEFERRED_PODS=$((DEFERRED_PODS + 1))
      continue
    fi
    pvc="${pvc_csv}"

    local zone region
    zone=$(kubectl get node "${node}" \
      -o jsonpath='{.metadata.labels.topology\.kubernetes\.io/zone}' 2>/dev/null || echo "")
    region=$(kubectl get node "${node}" \
      -o jsonpath='{.metadata.labels.topology\.kubernetes\.io/region}' 2>/dev/null || echo "us-central1")

    log "Fallback detected: Pod '${ns}/${pod}' on ${node_family} (Priority ${current_k}) node '${node}' (${zone}), PVC '${pvc}'"

    # Walk higher-priority tiers 0 .. (current_k - 1) in ComputeClass order
    local selected_idx="" selected_family="" selected_mt="" cand_idx
    for ((cand_idx = 0; cand_idx < current_k; cand_idx++)); do
      local cand_mt cand_family cand_min_cores cand_min_mem_gb cand_res_aff cand_res_spec cand_spot
      cand_mt=$(echo "${cc_json}" | jq -r --argjson i "${cand_idx}" '.spec.priorities[$i].machineType // empty')
      cand_family=$(echo "${cc_json}" | jq -r --argjson i "${cand_idx}" '.spec.priorities[$i].machineFamily // empty')
      if [[ -z "${cand_family}" && -n "${cand_mt}" ]]; then
        cand_family="${cand_mt%%-*}"
      fi
      if [[ -z "${cand_family}" ]]; then
        log "Skipping Priority ${cand_idx} in '${cc_name}': does not specify machineFamily or machineType."
        continue
      fi
      cand_min_cores=$(echo "${cc_json}" | jq -r --argjson i "${cand_idx}" '.spec.priorities[$i].minCores // 0')
      cand_min_mem_gb=$(echo "${cc_json}" | jq -r --argjson i "${cand_idx}" '.spec.priorities[$i].minMemoryGb // 0')
      cand_res_aff=$(echo "${cc_json}" | jq -r --argjson i "${cand_idx}" '.spec.priorities[$i].reservations.affinity // empty')
      cand_res_spec=$(echo "${cc_json}" | jq -c --argjson i "${cand_idx}" '[.spec.priorities[$i].reservations.specific[]? | {name: .name, zones: (.zones // [])}]')
      cand_spot=$(echo "${cc_json}" | jq -r --argjson i "${cand_idx}" 'if .spec.priorities[$i].spot == true then "true" else "false" end')

      if check_target_capacity \
        "${project}" "${region}" "${pinned_zone}" "${cc_name}" "${cc_json}" "${cand_idx}" \
        "${cand_family}" "${cand_mt}" "${cand_min_cores}" "${cand_min_mem_gb}" \
        "${cand_res_aff}" "${cand_res_spec}" "${cand_spot}"; then
        selected_idx="${cand_idx}"
        selected_family="${cand_family}"
        selected_mt="${cand_mt}"
        break
      fi
    done

    if [[ -z "${selected_idx}" ]]; then
      log "Deferring '${ns}/${pod}': no higher-priority tier (0..$((current_k - 1))) currently has available capacity."
      DEFERRED_PODS=$((DEFERRED_PODS + 1))
      break
    fi

    local pvc_json fallback_sc fallback_size fallback_pv target_data_disk_type rebalance_mode
    if ! pvc_json=$(kubectl get pvc "${pvc}" -n "${ns}" -o json 2>/dev/null) || [[ -z "${pvc_json}" ]]; then
      log "Deferring '${ns}/${pod}': failed to read PVC '${ns}/${pvc}'."
      DEFERRED_PODS=$((DEFERRED_PODS + 1))
      break
    fi
    fallback_sc=$(echo "${pvc_json}" | jq -r '.spec.storageClassName // empty' 2>/dev/null || echo "")
    fallback_size=$(echo "${pvc_json}" | jq -r '.spec.resources.requests.storage // empty' 2>/dev/null || echo "")
    fallback_pv=$(echo "${pvc_json}" | jq -r '.spec.volumeName // empty' 2>/dev/null || echo "")
    if [[ -z "${fallback_sc}" || -z "${fallback_size}" || -z "${fallback_pv}" ]]; then
      log "Deferring '${ns}/${pod}': PVC '${ns}/${pvc}' is missing storageClassName, requested storage size, or bound volumeName."
      DEFERRED_PODS=$((DEFERRED_PODS + 1))
      break
    fi

    detect_pv_disk_info "${fallback_pv}" "${zone}" "${project}"
    target_data_disk_type=$(resolve_target_data_disk_type "${fallback_sc}" "${selected_family}")

    if [[ -n "${DETECTED_PV_DISK_TYPE}" && "${DETECTED_PV_DISK_TYPE}" == "${target_data_disk_type}" ]] &&
      zones_allowed_in_capacity "${DETECTED_PV_ZONES}" "${LAST_CAPACITY_ZONES}"; then
      rebalance_mode="same-storage-reattach"
    else
      rebalance_mode="snapshot-hydration"
    fi

    log "Selected Priority ${selected_idx} (${selected_mt:-${selected_family}}) for '${ns}/${pod}': current_disk=${DETECTED_PV_DISK_TYPE:-unknown}, target_disk=${target_data_disk_type}, pv_zones=${DETECTED_PV_ZONES:-unknown}, target_zones=${LAST_CAPACITY_ZONES}, mode=${rebalance_mode}"

    if [[ "${DRY_RUN}" == "true" ]]; then
      local dry_preflight_rc=0
      preflight_rebalance_pod "${ns}" "${sts}" "${orig_replicas}" "${pod}" "${node}" "${healthcheck_url}" || dry_preflight_rc=$?
      if [[ "${dry_preflight_rc}" -eq 0 ]]; then
        log "Dry-run mode enabled: would rebalance '${ns}/${pod}' (PVC '${pvc}') from ${node_family} [P${current_k}] to ${selected_mt:-${selected_family}} [P${selected_idx}] using ${rebalance_mode}."
      elif [[ "${dry_preflight_rc}" -eq 2 ]]; then
        DEFERRED_PODS=$((DEFERRED_PODS + 1))
      else
        FAILED_PODS=$((FAILED_PODS + 1))
        break
      fi
      continue
    fi

    local rc=0
    rebalance_pod "${ns}" "${sts}" "${orig_replicas}" "${app_label}" "${cc_json}" \
      "${current_k}" "${selected_idx}" "${selected_family}" "${target_data_disk_type}" \
      "${rebalance_mode}" "${healthcheck_url}" "${pod}" "${node}" "${node_family}" \
      "${pvc}" "${fallback_sc}" "${fallback_size}" "${zone}" "${project}" || rc=$?
    if [[ "${rc}" -eq 0 ]]; then
      REBALANCED_PODS=$((REBALANCED_PODS + 1))
    elif [[ "${rc}" -eq 2 ]]; then
      DEFERRED_PODS=$((DEFERRED_PODS + 1))
    else
      FAILED_PODS=$((FAILED_PODS + 1))
      log "Stopping remaining iterations for StatefulSet '${ns}/${sts}' after hard failure on '${ns}/${pod}'."
      break
    fi
  done
}

main() {
  acquire_rebalancer_lease

  local project
  project=$(get_project_id)

  local targets=()
  if [[ -n "${STATEFULSET}" ]]; then
    targets+=("${NAMESPACE}|${STATEFULSET}")
  elif [[ "${ALL_NAMESPACES}" == "true" ]]; then
    log "Scanning all non-system namespaces for StatefulSets..."
    while IFS='|' read -r ns sts; do
      [[ -z "${ns}" || -z "${sts}" ]] && continue
      targets+=("${ns}|${sts}")
    done < <(kubectl get statefulsets -A -o json 2>/dev/null |
      jq -r '
        .items[]
        | select(
            .metadata.namespace != "kube-system"
            and .metadata.namespace != "kube-public"
            and .metadata.namespace != "kube-node-lease"
            and .metadata.namespace != "gke-gmp-system"
            and (.metadata.namespace | startswith("gke-managed-") | not)
          )
        | [.metadata.namespace, .metadata.name]
        | join("|")
      ')
  else
    log "Scanning namespace '${NAMESPACE}' for StatefulSets..."
    while IFS='|' read -r ns sts; do
      [[ -z "${ns}" || -z "${sts}" ]] && continue
      targets+=("${ns}|${sts}")
    done < <(kubectl get statefulsets -n "${NAMESPACE}" -o json 2>/dev/null |
      jq -r '.items[] | [.metadata.namespace, .metadata.name] | join("|")')
  fi

  if [[ "${#targets[@]}" -eq 0 ]]; then
    log "No StatefulSets found. Exiting."
    exit 0
  fi

  for target in "${targets[@]}"; do
    if [[ "${MAX_REBALANCES_PER_RUN}" -gt 0 && "${REBALANCED_PODS}" -ge "${MAX_REBALANCES_PER_RUN}" ]]; then
      log "Reached MAX_REBALANCES_PER_RUN=${MAX_REBALANCES_PER_RUN}; skipping remaining StatefulSets."
      break
    fi
    local ns sts
    IFS='|' read -r ns sts <<<"${target}"
    reconcile_statefulset "${ns}" "${sts}" "${project}"
  done

  log "Summary: scanned=${SCANNED_STS}, skipped=${SKIPPED_STS}, optimal=${OPTIMAL_STS}, rebalanced_pods=${REBALANCED_PODS}, deferred_pods=${DEFERRED_PODS}, failed_pods=${FAILED_PODS}"

  if [[ "${FAILED_PODS}" -gt 0 ]]; then
    exit 1
  fi
}

main "$@"
