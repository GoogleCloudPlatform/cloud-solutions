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
# Helper script to collect cluster operating mode, compute, storage,
# workload profile, regional quotas, and reservation summaries for
# LLM analysis. Emits compact JSON to avoid context window explosion.

set -o errexit
set -o nounset
set -o pipefail

output_json() {
  local cluster_name="${1:-}"
  local target_region="${2:-}"
  local catalog_dir="${3:-${CATALOG_DIR:-}}"
  local target_location=""
  local ctx_project=""
  local sample_zone=""

  # Derive cluster name, project, and location from GKE kubeconfig context
  local current_context
  current_context=$(kubectl config current-context 2>/dev/null || echo "")
  if [[ "${current_context}" == gke_* ]]; then
    local ctx_prefix ctx_loc ctx_cluster
    IFS='_' read -r ctx_prefix ctx_project ctx_loc ctx_cluster <<<"${current_context}"
    if [[ "${ctx_prefix}" == "gke" ]]; then
      if [[ -z "${cluster_name}" || "${cluster_name}" == "current-cluster" ]]; then
        cluster_name="${ctx_cluster:-current-cluster}"
      fi
      if [[ -z "${target_location}" ]]; then
        target_location="${ctx_loc:-}"
      fi
      if [[ -z "${target_region}" && -n "${ctx_loc}" ]]; then
        target_region="${ctx_loc}"
      fi
    fi
  fi

  if [[ -z "${cluster_name}" ]]; then
    cluster_name="current-cluster"
  fi

  local project_id="${ctx_project}"
  if [[ -z "${project_id}" ]] && command -v gcloud &>/dev/null; then
    # Ignore gcloud config errors when no default project is configured.
    project_id=$(gcloud config get-value project 2>/dev/null || echo "")
    if [[ "${project_id}" == "(unset)" ]]; then
      project_id=""
    fi
  fi
  if [[ -z "${project_id}" ]]; then
    project_id="unknown"
  fi

  # Collect node architectures & machine families (with timeout protection)
  local node_summary
  node_summary=$(kubectl get nodes --request-timeout=5s -o jsonpath='{range .items[*]}{.metadata.labels.node\.kubernetes\.io/instance-type}{" "}{.metadata.labels.cloud\.google\.com/machine-family}{"\n"}{end}' 2>/dev/null | sort | uniq -c || echo "none")

  # Detect region/location if not passed or derived from context
  local node_zone
  node_zone=$(kubectl get nodes --request-timeout=5s -o jsonpath='{.items[0].metadata.labels.topology\.kubernetes\.io/zone}' 2>/dev/null || echo "")
  if [[ -n "${node_zone}" ]]; then
    sample_zone="${node_zone}"
  fi

  if [[ -z "${target_region}" ]]; then
    if [[ -n "${node_zone}" ]]; then
      target_region="${node_zone}"
      if [[ -z "${target_location}" ]]; then
        target_location="${node_zone}"
      fi
    else
      target_region=$(gcloud config get-value compute/region 2>/dev/null || echo "")
    fi
  fi

  if [[ -z "${target_location}" && -n "${target_region}" ]]; then
    target_location="${target_region}"
  fi

  # Normalize zonal location (e.g., us-central1-a) to region (us-central1)
  if [[ "${target_region}" =~ ^([a-z]+-[a-z0-9]+)-[a-z]$ ]]; then
    if [[ -z "${sample_zone}" ]]; then
      sample_zone="${target_region}"
    fi
    target_region="${BASH_REMATCH[1]}"
  fi

  # Detect cluster operating mode (autopilot vs standard) and control plane version
  local cluster_mode="unknown"
  local cluster_version="unknown"
  if [[ "${cluster_name}" != "current-cluster" && -n "${target_location}" ]] && command -v gcloud &>/dev/null; then
    local describe_args=("${cluster_name}" "--location=${target_location}" "--format=json(autopilot.enabled,currentMasterVersion)")
    if [[ -n "${ctx_project}" ]]; then
      describe_args+=("--project=${ctx_project}")
    fi
    local cluster_meta=""
    # Ignore gcloud describe errors (for example, restricted IAM or non-GKE context)
    # and fall back to Kubernetes API detection below.
    cluster_meta=$(gcloud container clusters describe "${describe_args[@]}" 2>/dev/null || echo "")
    if [[ -n "${cluster_meta}" ]]; then
      local autopilot_flag
      autopilot_flag=$(echo "${cluster_meta}" | jq -r '.autopilot.enabled // false' 2>/dev/null || echo "")
      if [[ "${autopilot_flag,,}" == "true" ]]; then
        cluster_mode="autopilot"
      elif [[ "${autopilot_flag,,}" == "false" ]]; then
        cluster_mode="standard"
      fi
      local master_version
      master_version=$(echo "${cluster_meta}" | jq -r '.currentMasterVersion // empty' 2>/dev/null || echo "")
      if [[ -n "${master_version}" ]]; then
        cluster_version="${master_version}"
      fi
    fi
  fi

  # Fallback version detection from the Kubernetes API server if gcloud describe
  # did not return currentMasterVersion.
  if [[ "${cluster_version}" == "unknown" ]]; then
    local server_version
    server_version=$(kubectl version -o json --request-timeout=5s 2>/dev/null | jq -r '.serverVersion.gitVersion // empty' 2>/dev/null || echo "")
    if [[ -n "${server_version}" ]]; then
      cluster_version="${server_version#v}"
    fi
  fi

  # Fallback detection using GKE Autopilot Warden webhook if gcloud describe failed.
  # Leave cluster_mode as "unknown" otherwise so the skill prompts instead of
  # misclassifying an Autopilot cluster as Standard.
  if [[ "${cluster_mode}" == "unknown" ]]; then
    if kubectl get validatingwebhookconfiguration \
      warden-validating.config.common-webhooks.networking.gke.io \
      --request-timeout=5s &>/dev/null; then
      cluster_mode="autopilot"
    fi
  fi

  # Collect storage classes & binding modes
  local sc_summary
  sc_summary=$(kubectl get storageclass --request-timeout=5s -o jsonpath='{range .items[*]}{.metadata.name}{"|"}{.provisioner}{"|"}{.volumeBindingMode}{"\n"}{end}' 2>/dev/null || echo "none")

  # Collect pod CPU/memory request distributions (drain stream with awk to avoid SIGPIPE)
  local pod_requests
  pod_requests=$(kubectl get pods -A --request-timeout=5s -o jsonpath='{range .items[*].spec.containers[*]}{.resources.requests.cpu}{"|"}{.resources.requests.memory}{"\n"}{end}' 2>/dev/null | awk '$0 != "|" && count < 50 { print; count++ }' || echo "none")

  # Collect regional CPU quotas if region and gcloud are available.
  # C4 and N4 use Cloud Quotas CPUS_PER_VM_FAMILY (vm_family="C4"/"N4")
  # rather than C4_CPUS/N4_CPUS in `gcloud compute regions describe`.
  local quotas_json="null"
  local gcloud_proj_args=()
  if [[ -n "${ctx_project}" ]]; then
    gcloud_proj_args=("--project=${ctx_project}")
  fi

  if [[ -n "${target_region}" ]] && command -v gcloud &>/dev/null; then
    local quota_raw
    quota_raw=$(gcloud compute regions describe "${target_region}" "${gcloud_proj_args[@]}" --format="json(quotas)" 2>/dev/null || echo "")
    if [[ -n "${quota_raw}" ]]; then
      quotas_json=$(echo "${quota_raw}" | jq -c '[.quotas[]? | select(.metric | test("^((N2|C3)_CPUS|CPUS|PREEMPTIBLE_CPUS)$")) | {metric: .metric, limit: .limit, usage: .usage}]' 2>/dev/null || echo "null")
    fi
  fi

  # Cache live Compute Engine reservations and zonal machine catalog outside repo
  if [[ -z "${catalog_dir}" ]]; then
    catalog_dir="/tmp/gke-crossgen-manifests/${cluster_name}"
  fi
  local machine_types_file="${catalog_dir}/machine-types.json"
  local reservations_file="${catalog_dir}/reservations.json"
  local reservations_summary_json="[]"
  local catalog_files_json="null"

  if [[ -n "${target_region}" ]] && command -v gcloud &>/dev/null; then
    mkdir -p "${catalog_dir}"

    local res_raw
    res_raw=$(gcloud compute reservations list "${gcloud_proj_args[@]}" \
      --filter="zone~/${target_region}-[a-z]$ AND status=READY" \
      --format="json" 2>/dev/null || echo "[]")
    if [[ -z "${res_raw}" ]]; then
      res_raw="[]"
    fi
    printf '%s\n' "${res_raw}" >"${reservations_file}"

    # Pick sampleZone from existing node, READY reservation, or first UP zone
    if [[ -z "${sample_zone}" ]]; then
      sample_zone=$(echo "${res_raw}" | jq -r '.[0].zone // "" | split("/") | last' 2>/dev/null || echo "")
    fi
    if [[ -z "${sample_zone}" ]]; then
      sample_zone=$(gcloud compute zones list "${gcloud_proj_args[@]}" \
        --filter="region:(${target_region}) AND status=UP" \
        --format="value(name)" --limit=1 2>/dev/null || echo "")
    fi
    if [[ -z "${sample_zone}" ]]; then
      sample_zone="${target_region}-a"
    fi

    local mt_raw
    mt_raw=$(gcloud compute machine-types list "${gcloud_proj_args[@]}" \
      --zones="${sample_zone}" \
      --format="json(name,zone,guestCpus,memoryMb)" 2>/dev/null || echo "[]")
    if [[ -z "${mt_raw}" ]]; then
      mt_raw="[]"
    fi
    printf '%s\n' "${mt_raw}" >"${machine_types_file}"

    reservations_summary_json=$(jq -c -n \
      --slurpfile res "${reservations_file}" \
      --slurpfile mts "${machine_types_file}" '
      ($mts[0] // [] | map({key: .name, value: {guestCpus: .guestCpus, memoryGb: (.memoryMb / 1024)}}) | from_entries) as $mtmap
      | ($res[0] // [])
      | map(
          (.specificReservation.instanceProperties.machineType // "") as $mt
          | {
              name: .name,
              zone: ((.zone // "") | split("/") | last),
              machineType: $mt,
              count: ((.specificReservation.count // 0) | tonumber),
              inUseCount: ((.specificReservation.inUseCount // 0) | tonumber),
              specificReservationRequired: (.specificReservationRequired // false),
              guestCpus: ($mtmap[$mt].guestCpus // null),
              memoryGb: ($mtmap[$mt].memoryGb // null)
            }
        )
    ' 2>/dev/null || echo "[]")

    catalog_files_json=$(jq -c -n \
      --arg mt "${machine_types_file}" \
      --arg res "${reservations_file}" \
      '{machineTypes: $mt, reservations: $res}')
  fi

  cat <<EOF
{
  "cluster": "${cluster_name}",
  "project": "${project_id}",
  "clusterMode": "${cluster_mode}",
  "clusterVersion": "${cluster_version}",
  "region": "${target_region:-unknown}",
  "sampleZone": "${sample_zone:-unknown}",
  "nodes": $(echo "${node_summary}" | jq -R -s -c 'split("\n") | map(select(length > 0))'),
  "storageClasses": $(echo "${sc_summary}" | jq -R -s -c 'split("\n") | map(select(length > 0))'),
  "samplePodRequests": $(echo "${pod_requests}" | jq -R -s -c 'split("\n") | map(select(length > 0))'),
  "regionalQuotas": ${quotas_json},
  "reservations": ${reservations_summary_json},
  "catalogFiles": ${catalog_files_json}
}
EOF
}

output_json "${1:-}" "${2:-}" "${3:-}"
