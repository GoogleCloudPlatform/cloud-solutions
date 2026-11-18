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
# Scans one or more StatefulSets (single StatefulSet, single namespace, or all
# non-system namespaces), detects pods running on ComputeClass fallback tiers,
# verifies target family capacity availability, quiesces the tail fallback pod,
# snapshots its cleanly unmounted PVC, waits for the idle fallback node to scale
# down, and hydrates the StatefulSet PVC from the VolumeSnapshot onto the
# preferred machine family and storage tier with zero data loss.

set -o errexit
set -o nounset
set -o pipefail

NAMESPACE="${NAMESPACE:-default}"
ALL_NAMESPACES="${ALL_NAMESPACES:-false}"
STATEFULSET="${STATEFULSET:-}"
DRY_RUN="${DRY_RUN:-false}"
# Default 900s covers GKE Autopilot's unneeded-node scale-down window (~10m)
# when Warden prevents immediate kubectl drain.
NODE_DELETE_TIMEOUT="${NODE_DELETE_TIMEOUT:-900}"
POD_READY_TIMEOUT="${POD_READY_TIMEOUT:-360}"
CLEANUP_SNAPSHOT="${CLEANUP_SNAPSHOT:-false}"
SNAPSHOT_CLASS="${SNAPSHOT_CLASS:-gke-pd-snapshot-class}"
PRE_QUIESCE_CMD="${PRE_QUIESCE_CMD:-}"

SCANNED_STS=0
SKIPPED_STS=0
OPTIMAL_STS=0
REBALANCED_PODS=0
DEFERRED_PODS=0
FAILED_PODS=0

log() {
  echo "[$(date +'%Y-%m-%d %H:%M:%S')] $*"
}

get_project_id() {
  local project="${PROJECT_ID:-}"
  if [[ -z "${project}" ]] && command -v gcloud &>/dev/null; then
    project=$(gcloud config get-value project 2>/dev/null || echo "")
    if [[ "${project}" == "(unset)" ]]; then
      project=""
    fi
  fi
  if [[ -z "${project}" ]] && command -v curl &>/dev/null; then
    project=$(curl -fsS --max-time 2 -H "Metadata-Flavor: Google" \
      "http://metadata.google.internal/computeMetadata/v1/project/project-id" 2>/dev/null || echo "")
  fi
  echo "${project}"
}

get_access_token() {
  local token=""
  if command -v gcloud &>/dev/null; then
    token=$(gcloud auth print-access-token 2>/dev/null || echo "")
  fi
  if [[ -z "${token}" ]] && command -v curl &>/dev/null; then
    token=$(curl -fsS --max-time 2 -H "Metadata-Flavor: Google" \
      "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token" 2>/dev/null |
      jq -r '.access_token // empty' 2>/dev/null || echo "")
  fi
  echo "${token}"
}

ensure_snapshot_class() {
  kubectl apply -f - >/dev/null <<EOF
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshotClass
metadata:
  name: ${SNAPSHOT_CLASS}
driver: pd.csi.storage.gke.io
deletionPolicy: Delete
EOF
}

apply_volume_snapshot() {
  local ns="$1"
  local snap_name="$2"
  local fallback_pvc="$3"

  kubectl apply -f - <<EOF
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshot
metadata:
  name: ${snap_name}
  namespace: ${ns}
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

check_target_capacity() {
  local project="$1"
  local region="$2"
  local zone="$3"
  local cc_name="$4"
  local target_family="$5"
  local target_mt="$6"
  local target_min_cores="$7"
  local target_min_mem_gb="$8"
  local res_affinity="$9"
  local res_specific_json="${10}"
  local target_spot="${11}"

  log "Checking capacity availability for ${target_mt:-${target_family}} in ${zone:-${region}} (affinity=${res_affinity:-none}, minCores=${target_min_cores}, minMemoryGb=${target_min_mem_gb}, spot=${target_spot})..."

  # 1. Reservation-backed Priority 0 (AnyThenFail / Specific)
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
      res_json=$(gcloud compute reservations list --project "${project}" \
        --filter="${res_filter}" --format="json" 2>/dev/null || echo "[]")
    elif command -v curl &>/dev/null; then
      local token
      token=$(get_access_token)
      if [[ -n "${token}" ]]; then
        if [[ -n "${zone}" ]]; then
          res_json=$(curl -fsS --max-time 10 \
            -H "Authorization: Bearer ${token}" \
            "https://compute.googleapis.com/compute/v1/projects/${project}/zones/${zone}/reservations" 2>/dev/null |
            jq -c '[.items[]? | select(.status == "READY")]' 2>/dev/null || echo "[]")
        elif [[ -n "${region}" ]]; then
          res_json=$(curl -fsS --max-time 10 \
            -H "Authorization: Bearer ${token}" \
            "https://compute.googleapis.com/compute/v1/projects/${project}/aggregated/reservations" 2>/dev/null |
            jq -c --arg reg "${region}" '[.items | to_entries[]? | select(.key | startswith("zones/" + $reg + "-")) | .value.reservations[]? | select(.status == "READY")]' 2>/dev/null || echo "[]")
        fi
      fi
    fi

    local free_slots
    free_slots=$(echo "${res_json}" | jq -r \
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
                      if $std.tier == "highcpu" then 1.875
                      elif $std.tier == "standard" then 3.75
                      elif $std.tier == "highmem" then 7.5
                      else 4 end
                    else
                      if $std.tier == "highcpu" then 2
                      elif $std.tier == "standard" then 4
                      elif $std.tier == "highmem" then 8
                      elif $std.tier == "megamem" then 14
                      elif $std.tier == "ultramem" then 24
                      else 4 end
                    end
                  ) as $gb_per_vcpu
                | ($vcpu >= $min_cores) and (($vcpu * $gb_per_vcpu) >= $min_mem)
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
        | ((.specificReservation.count // 0 | tonumber) - (.specificReservation.inUseCount // 0 | tonumber))
        | if . > 0 then . else 0 end
      ] | add // 0
    ' 2>/dev/null || echo "0")

    log "Available free reserved ${target_mt:-${target_family}} slots in ${zone:-${region}}: ${free_slots}"
    if [[ "${free_slots}" -lt 1 ]]; then
      log "No free reserved ${target_mt:-${target_family}} capacity available (affinity=${res_affinity})."
      return 1
    fi
    return 0
  fi

  # 2. Spot Priority 0 — query GA Compute Engine v1 Capacity Advisory API
  if [[ "${target_spot}" == "true" ]]; then
    local obtainability="1.0"
    local token
    token=$(get_access_token)
    if [[ -n "${project}" && -n "${token}" ]] && command -v curl &>/dev/null; then
      local sample_type="${target_mt:-${target_family}-standard-4}"
      local api_url="https://compute.googleapis.com/compute/v1/projects/${project}/regions/${region}/advice/capacity"
      local payload="{\"distributionPolicy\":{\"targetShape\":\"ANY_SINGLE_ZONE\"},\"instanceFlexibilityPolicy\":{\"instanceSelections\":{\"s1\":{\"machineTypes\":[\"${sample_type}\"]}}},\"instanceProperties\":{\"scheduling\":{\"provisioningModel\":\"SPOT\"}},\"size\":1}"
      local score
      score=$(curl -fsS --max-time 10 -X POST \
        -H "Authorization: Bearer ${token}" \
        -H "Content-Type: application/json" \
        "${api_url}" -d "${payload}" 2>/dev/null |
        jq -r '.recommendations[0].scores.obtainability // empty' 2>/dev/null || echo "")
      if [[ -n "${score}" ]]; then
        obtainability="${score}"
      fi
    fi
    log "Target Spot family ${target_family} obtainability score: ${obtainability}"
    return 0
  fi

  # 3. On-Demand Priority 0 — inspect ComputeClass control-plane cooldown status
  local constrained_msg
  constrained_msg=$(kubectl get computeclass "${cc_name}" -o json 2>/dev/null |
    jq -r '.status.priorityStatuses[]? | select(.identifier == "0") | .conditions[]? | select(.type == "ProvisioningConstrained" and .status == "True") | .message // empty' 2>/dev/null || echo "")
  if [[ -n "${constrained_msg}" ]]; then
    log "ComputeClass '${cc_name}' Priority 0 status note: ${constrained_msg}"
  fi
  return 0
}

rebalance_pod() {
  local ns="$1"
  local sts="$2"
  local orig_replicas="$3"
  local app_label="$4"
  local target_family="$5"
  local target_disk_type="$6"
  local fallback_pod="$7"
  local fallback_node="$8"
  local fallback_family="$9"
  local fallback_pvc="${10}"
  local fallback_zone="${11}"
  local project="${12}"

  local fallback_sc
  fallback_sc=$(kubectl get pvc "${fallback_pvc}" -n "${ns}" \
    -o jsonpath='{.spec.storageClassName}' 2>/dev/null || echo "dynamic-sc")
  local fallback_size
  fallback_size=$(kubectl get pvc "${fallback_pvc}" -n "${ns}" \
    -o jsonpath='{.spec.resources.requests.storage}' 2>/dev/null || echo "50Gi")

  local fallback_ordinal="${fallback_pod##*-}"
  if ! [[ "${fallback_ordinal}" =~ ^[0-9]+$ ]]; then
    log "Error: Could not parse StatefulSet ordinal from pod '${fallback_pod}'."
    return 1
  fi

  # Scaling a StatefulSet down to fallback_ordinal only safely recycles the
  # highest-ordinal replica. Defer intermediate ordinals to avoid disrupting
  # healthy higher-ordinal pods (and risking quorum loss).
  local current_replicas
  current_replicas=$(kubectl get statefulset "${sts}" -n "${ns}" \
    -o jsonpath='{.spec.replicas}' 2>/dev/null || echo "${orig_replicas}")
  if [[ "${fallback_ordinal}" -ne $((current_replicas - 1)) ]]; then
    log "Deferring '${ns}/${fallback_pod}': ordinal ${fallback_ordinal} is not the highest replica (current replicas=${current_replicas}); scaling down would disrupt higher-ordinal pods."
    return 2
  fi
  local quiesce_replicas="${fallback_ordinal}"

  # Keep VolumeSnapshot name <= 63 chars (DNS-1123)
  local snap_suffix="-rebalance-snap"
  local max_prefix=$((63 - ${#snap_suffix}))
  local snap_name="${fallback_pvc:0:${max_prefix}}${snap_suffix}"

  if [[ -n "${PRE_QUIESCE_CMD}" ]]; then
    log "Running PRE_QUIESCE_CMD safety hook for '${ns}/${fallback_pod}'..."
    if ! NAMESPACE="${ns}" STATEFULSET="${sts}" FALLBACK_POD="${fallback_pod}" \
      FALLBACK_PVC="${fallback_pvc}" bash -c "${PRE_QUIESCE_CMD}"; then
      log "PRE_QUIESCE_CMD failed for '${ns}/${fallback_pod}'; aborting rebalance for this replica."
      return 1
    fi
  fi

  # Step A: Quiesce the fallback pod first so the volume unmounts cleanly and
  # receives no writes after the snapshot point.
  log "Step A: Quiescing '${ns}/${fallback_pod}' (scaling ${sts} to ${quiesce_replicas}) so '${fallback_pvc}' unmounts cleanly before snapshotting..."
  if ! kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${quiesce_replicas}"; then
    log "ERROR: Failed to scale StatefulSet '${ns}/${sts}' to ${quiesce_replicas}."
    return 1
  fi
  if ! kubectl wait --namespace "${ns}" \
    --for=delete "pod/${fallback_pod}" \
    --timeout=120s; then
    log "ERROR: Timed out waiting for '${ns}/${fallback_pod}' deletion; restoring replicas to ${orig_replicas}."
    kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}" || true
    return 1
  fi

  # Step B: Snapshot the cleanly unmounted PVC and confirm ReadyToUse BEFORE
  # deleting the live PVC. Every step is explicitly guarded because Bash
  # disables errexit inside functions whose exit code is checked by callers.
  log "Step B: Ensuring VolumeSnapshotClass '${SNAPSHOT_CLASS}' exists and snapshotting unmounted PVC '${ns}/${fallback_pvc}'..."
  if ! ensure_snapshot_class; then
    log "ERROR: Failed to ensure VolumeSnapshotClass '${SNAPSHOT_CLASS}'; preserving PVC '${fallback_pvc}' and restoring replicas to ${orig_replicas}."
    kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}" || true
    return 1
  fi
  if ! apply_volume_snapshot "${ns}" "${snap_name}" "${fallback_pvc}"; then
    log "ERROR: Failed to create VolumeSnapshot '${ns}/${snap_name}'; preserving PVC '${fallback_pvc}' and restoring replicas to ${orig_replicas}."
    kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}" || true
    return 1
  fi

  log "Waiting for VolumeSnapshot '${ns}/${snap_name}' to become ReadyToUse..."
  if ! kubectl wait --namespace "${ns}" \
    --for=jsonpath='{.status.readyToUse}'=true \
    "volumesnapshot/${snap_name}" \
    --timeout=180s; then
    log "ERROR: VolumeSnapshot '${ns}/${snap_name}' did not become ReadyToUse; preserving live PVC '${fallback_pvc}' and restoring replicas to ${orig_replicas}."
    kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}" || true
    return 1
  fi

  log "Snapshot '${ns}/${snap_name}' is ReadyToUse. Deleting fallback PVC '${ns}/${fallback_pvc}'..."
  if ! kubectl delete pvc "${fallback_pvc}" -n "${ns}" --wait=true; then
    log "ERROR: Failed to delete fallback PVC '${ns}/${fallback_pvc}'; VolumeSnapshot '${ns}/${snap_name}' is preserved."
    return 1
  fi

  # Wait for fallback node removal only if no other workload pods remain on it
  local remaining_pods
  remaining_pods=$(kubectl get pods -A --field-selector "spec.nodeName=${fallback_node}" -o json 2>/dev/null |
    jq -r '[.items[] | select(.metadata.namespace != "kube-system" and .metadata.namespace != "gke-gmp-system" and (.metadata.namespace | startswith("gke-managed-") | not))] | length' 2>/dev/null || echo "0")

  if [[ "${remaining_pods}" -eq 0 ]]; then
    log "Step C: Waiting up to ${NODE_DELETE_TIMEOUT}s for idle fallback ${fallback_family} node '${fallback_node}' to scale down..."
    # Best-effort drain: immediately drains on GKE Standard, whereas GKE
    # Autopilot Warden rejects node drain/cordon and removes idle nodes
    # automatically through Cluster Autoscaler scale-down.
    kubectl drain "${fallback_node}" --delete-emptydir-data --ignore-daemonsets --force 2>/dev/null || true
    if ! kubectl wait --for=delete "node/${fallback_node}" --timeout="${NODE_DELETE_TIMEOUT}s"; then
      log "ERROR: Timed out waiting for fallback node '${fallback_node}' deletion; aborting to avoid rescheduling onto '${fallback_family}'. VolumeSnapshot '${ns}/${snap_name}' is preserved for recovery."
      return 1
    fi
  else
    log "Step C: Skipping node deletion wait; ${remaining_pods} non-system pod(s) still active on '${fallback_node}'."
  fi

  log "Step D: Recreating '${ns}/${fallback_pvc}' (${fallback_sc}, ${fallback_size}) hydrated from VolumeSnapshot '${snap_name}'..."
  if ! apply_hydrated_pvc "${ns}" "${fallback_pvc}" "${app_label}" "${fallback_sc}" "${snap_name}" "${fallback_size}"; then
    log "ERROR: Failed to recreate PVC '${ns}/${fallback_pvc}'; VolumeSnapshot '${ns}/${snap_name}' is preserved."
    return 1
  fi

  log "Step E: Scaling '${ns}/${sts}' back to ${orig_replicas} and waiting for '${fallback_pod}' on '${target_family}'..."
  if ! kubectl scale statefulset "${sts}" -n "${ns}" --replicas="${orig_replicas}"; then
    log "ERROR: Failed to scale StatefulSet '${ns}/${sts}' back to ${orig_replicas}; VolumeSnapshot '${ns}/${snap_name}' is preserved."
    return 1
  fi
  if ! kubectl wait --namespace "${ns}" \
    --for=condition=Ready "pod/${fallback_pod}" \
    --timeout="${POD_READY_TIMEOUT}s"; then
    log "ERROR: Timed out waiting for '${ns}/${fallback_pod}' to become Ready."
    return 1
  fi

  local new_node new_zone new_family new_instance_type new_boot_disk new_pv new_disk_type=""
  new_node=$(kubectl get pod "${fallback_pod}" -n "${ns}" -o jsonpath='{.spec.nodeName}')
  new_zone=$(kubectl get node "${new_node}" -o jsonpath='{.metadata.labels.topology\.kubernetes\.io/zone}' 2>/dev/null || echo "")
  if [[ -z "${new_zone}" ]]; then
    new_zone="${fallback_zone}"
  fi
  new_family=$(kubectl get node "${new_node}" -o jsonpath='{.metadata.labels.cloud\.google\.com/machine-family}')
  new_instance_type=$(kubectl get node "${new_node}" -o jsonpath='{.metadata.labels.node\.kubernetes\.io/instance-type}')
  new_boot_disk=$(kubectl get node "${new_node}" -o jsonpath='{.metadata.labels.cloud\.google\.com/gke-boot-disk}')
  new_pv=$(kubectl get pvc "${fallback_pvc}" -n "${ns}" -o jsonpath='{.spec.volumeName}')

  if [[ -n "${project}" && -n "${new_zone}" && -n "${new_pv}" ]] && command -v gcloud &>/dev/null; then
    new_disk_type=$(gcloud compute disks describe "${new_pv}" \
      --zone "${new_zone}" --project "${project}" \
      --format="value(type.basename())" 2>/dev/null || echo "")
  fi

  if [[ "${CLEANUP_SNAPSHOT}" == "true" ]]; then
    kubectl delete volumesnapshot "${snap_name}" -n "${ns}" --ignore-not-found
  fi

  log "Rebalance complete for '${ns}/${fallback_pod}':"
  log "  Pod:      ${fallback_pod} (${fallback_family} -> ${new_family} / ${new_instance_type})"
  log "  Node:     ${new_node} (${new_zone:-unknown}, bootDisk=${new_boot_disk:-unknown})"
  log "  Volume:   ${fallback_pvc} -> ${new_pv} (diskType=${new_disk_type:-${target_disk_type}})"
  log "  Snapshot: ${snap_name}"

  if [[ "${new_family}" != "${target_family}" ]]; then
    log "Warning: Pod '${ns}/${fallback_pod}' rescheduled onto '${new_family}' instead of '${target_family}'."
    return 1
  fi
  return 0
}

reconcile_statefulset() {
  local ns="$1"
  local sts="$2"
  local project="$3"

  SCANNED_STS=$((SCANNED_STS + 1))

  local orig_replicas
  orig_replicas=$(kubectl get statefulset "${sts}" -n "${ns}" \
    -o jsonpath='{.spec.replicas}' 2>/dev/null || echo "0")
  log "Inspecting StatefulSet '${ns}/${sts}' (replicas=${orig_replicas})..."

  # Extract referenced ComputeClass from pod nodeSelector or annotations
  local cc_name
  cc_name=$(kubectl get statefulset "${sts}" -n "${ns}" \
    -o jsonpath='{.spec.template.spec.nodeSelector.cloud\.google\.com/compute-class}' 2>/dev/null || echo "")
  if [[ -z "${cc_name}" ]]; then
    cc_name=$(kubectl get statefulset "${sts}" -n "${ns}" \
      -o jsonpath='{.spec.template.metadata.annotations.computeclass\.gke\.io/name}' 2>/dev/null || echo "")
  fi
  if [[ -z "${cc_name}" ]]; then
    cc_name=$(kubectl get statefulset "${sts}" -n "${ns}" \
      -o jsonpath='{.spec.template.metadata.annotations.cloud\.google\.com/compute-class}' 2>/dev/null || echo "")
  fi

  if [[ -z "${cc_name}" ]]; then
    log "Skipping '${ns}/${sts}': no ComputeClass nodeSelector or annotation found."
    SKIPPED_STS=$((SKIPPED_STS + 1))
    return 0
  fi

  local cc_json
  cc_json=$(kubectl get computeclass "${cc_name}" -o json 2>/dev/null || echo "{}")

  local target_family target_mt target_min_cores target_min_mem_gb target_disk_type target_res_affinity target_res_specific_json target_spot
  target_mt=$(echo "${cc_json}" | jq -r '.spec.priorities[0].machineType // empty')
  target_family=$(echo "${cc_json}" | jq -r '.spec.priorities[0].machineFamily // empty')
  if [[ -z "${target_family}" && -n "${target_mt}" ]]; then
    target_family="${target_mt%%-*}"
  fi
  if [[ -z "${target_family}" ]]; then
    log "Skipping '${ns}/${sts}': ComputeClass '${cc_name}' Priority 0 does not specify machineFamily or machineType."
    SKIPPED_STS=$((SKIPPED_STS + 1))
    return 0
  fi

  target_min_cores=$(echo "${cc_json}" | jq -r '.spec.priorities[0].minCores // 0')
  target_min_mem_gb=$(echo "${cc_json}" | jq -r '.spec.priorities[0].minMemoryGb // 0')
  target_disk_type=$(echo "${cc_json}" | jq -r '.spec.priorities[0].storage.bootDiskType // "hyperdisk-balanced"')
  target_res_affinity=$(echo "${cc_json}" | jq -r '.spec.priorities[0].reservations.affinity // empty')
  target_res_specific_json=$(echo "${cc_json}" | jq -c '[.spec.priorities[0].reservations.specific[]? | {name: .name, zones: (.zones // [])}]')
  target_spot=$(echo "${cc_json}" | jq -r 'if .spec.priorities[0].spot == true then "true" else "false" end')

  log "StatefulSet '${ns}/${sts}' uses ComputeClass '${cc_name}' -> Priority 0: ${target_mt:-${target_family}} (${target_disk_type}, minCores=${target_min_cores}, minMemoryGb=${target_min_mem_gb}, affinity=${target_res_affinity:-none}, spot=${target_spot})"

  # Find all fallback pods belonging to this StatefulSet (highest ordinal first)
  local fallback_entries=()
  while IFS='|' read -r pod node pvc; do
    [[ -z "${pod}" || -z "${node}" ]] && continue
    local node_family
    node_family=$(kubectl get node "${node}" \
      -o jsonpath='{.metadata.labels.cloud\.google\.com/machine-family}' 2>/dev/null || echo "")
    if [[ -n "${node_family}" && "${node_family}" != "${target_family}" ]]; then
      fallback_entries+=("${pod}|${node}|${node_family}|${pvc}")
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
      | [
          .metadata.name,
          .spec.nodeName,
          ((.spec.volumes[]? | select(.persistentVolumeClaim != null) | .persistentVolumeClaim.claimName) // "")
        ]
      | join("|")
    ')

  if [[ "${#fallback_entries[@]}" -eq 0 ]]; then
    log "All pods in '${ns}/${sts}' are running on preferred '${target_family}' nodes."
    OPTIMAL_STS=$((OPTIMAL_STS + 1))
    return 0
  fi

  local app_label pinned_zone
  app_label=$(kubectl get statefulset "${sts}" -n "${ns}" \
    -o jsonpath='{.spec.template.metadata.labels.app}' 2>/dev/null || echo "${sts}")
  pinned_zone=$(kubectl get statefulset "${sts}" -n "${ns}" \
    -o jsonpath='{.spec.template.spec.nodeSelector.topology\.kubernetes\.io/zone}' 2>/dev/null || echo "")

  for entry in "${fallback_entries[@]}"; do
    local pod node node_family pvc
    IFS='|' read -r pod node node_family pvc <<<"${entry}"

    if [[ -z "${pvc}" ]]; then
      log "Skipping pod '${ns}/${pod}' on ${node_family}: no attached PersistentVolumeClaim (stateless pods migrate via ComputeClass activeMigration)."
      continue
    fi

    local zone region
    zone=$(kubectl get node "${node}" \
      -o jsonpath='{.metadata.labels.topology\.kubernetes\.io/zone}' 2>/dev/null || echo "")
    region=$(kubectl get node "${node}" \
      -o jsonpath='{.metadata.labels.topology\.kubernetes\.io/region}' 2>/dev/null || echo "us-central1")

    log "Fallback detected: Pod '${ns}/${pod}' on ${node_family} node '${node}' (${zone}), PVC '${pvc}'"

    # Check regional reservations unless the StatefulSet explicitly pins a zone.
    if ! check_target_capacity \
      "${project}" "${region}" "${pinned_zone}" "${cc_name}" \
      "${target_family}" "${target_mt}" "${target_min_cores}" "${target_min_mem_gb}" \
      "${target_res_affinity}" "${target_res_specific_json}" "${target_spot}"; then
      log "Deferring '${ns}/${pod}': target '${target_mt:-${target_family}}' capacity not currently available."
      DEFERRED_PODS=$((DEFERRED_PODS + 1))
      break
    fi

    if [[ "${DRY_RUN}" == "true" ]]; then
      log "Dry-run mode enabled: would rebalance '${ns}/${pod}' (PVC '${pvc}') from ${node_family} to ${target_mt:-${target_family}}."
      continue
    fi

    local rc=0
    rebalance_pod "${ns}" "${sts}" "${orig_replicas}" "${app_label}" "${target_family}" "${target_disk_type}" "${pod}" "${node}" "${node_family}" "${pvc}" "${zone}" "${project}" || rc=$?
    if [[ "${rc}" -eq 0 ]]; then
      REBALANCED_PODS=$((REBALANCED_PODS + 1))
    elif [[ "${rc}" -eq 2 ]]; then
      DEFERRED_PODS=$((DEFERRED_PODS + 1))
    else
      FAILED_PODS=$((FAILED_PODS + 1))
    fi
  done
}

main() {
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
    local ns sts
    IFS='|' read -r ns sts <<<"${target}"
    reconcile_statefulset "${ns}" "${sts}" "${project}"
  done

  log "Summary: scanned=${SCANNED_STS}, skipped_no_cc=${SKIPPED_STS}, optimal=${OPTIMAL_STS}, rebalanced_pods=${REBALANCED_PODS}, deferred_pods=${DEFERRED_PODS}, failed_pods=${FAILED_PODS}"

  if [[ "${FAILED_PODS}" -gt 0 ]]; then
    exit 1
  fi
}

main "$@"
