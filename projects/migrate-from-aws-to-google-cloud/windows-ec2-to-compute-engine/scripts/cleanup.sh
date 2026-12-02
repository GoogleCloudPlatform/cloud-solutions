#!/bin/bash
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

# Tears down the Google Cloud and AWS resources that the Windows Server
# migration demo creates, including the Migrate to Virtual Machines migration
# and AWS source, the Migration Center discovery job, the post-migration startup
# script, IAM access keys, and leftover EBS snapshots.

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly SCRIPT_DIR
DEMO_DIR="$(dirname -- "${SCRIPT_DIR}")"
readonly DEMO_DIR

if [[ ! -f "${DEMO_DIR}/temp/demo.env" ]]; then
  echo "Error: ${DEMO_DIR}/temp/demo.env not found." >&2
  exit 1
fi

# shellcheck source=/dev/null
source "${DEMO_DIR}/temp/demo.env"

readonly PREFIX="${TF_VAR_prefix:-vm-demo}"
cleanup_failed=0

gcloud auth print-access-token >/dev/null
caller_account="$(aws sts get-caller-identity --profile "${AWS_PROFILE}" --query Account --output text)"
if [[ "${caller_account}" != "${AWS_ACCOUNT_ID}" ]]; then
  echo "Error: The AWS CLI uses account ${caller_account}, but temp/demo.env expects ${AWS_ACCOUNT_ID}." >&2
  exit 1
fi

# Prints a Terraform output of terraform/aws as raw text, or nothing if the
# output doesn't exist, for example after terraform/aws is destroyed.
aws_output() {
  terraform -chdir="${DEMO_DIR}/terraform/aws" output -json "$1" 2>/dev/null | jq -r "${2:-strings}" 2>/dev/null || true
}

# terraform/gcp needs the cross_cloud input to destroy its resources.
if [[ -z "${TF_VAR_cross_cloud:-}" ]]; then
  cross_cloud="$(aws_output cross_cloud 'objects | tojson')"
  if [[ -n "${cross_cloud}" ]]; then
    printf '%s\n' "${cross_cloud}" >"${DEMO_DIR}/temp/cross_cloud.json"
    TF_VAR_cross_cloud="${cross_cloud}"
    export TF_VAR_cross_cloud
  fi
fi

service_enabled() {
  local enabled
  if ! enabled="$(gcloud services list --enabled --project="${GOOGLE_CLOUD_PROJECT_ID}" --filter="config.name=$1" --format="value(config.name)")"; then
    echo "Error: Failed to check whether service $1 is enabled." >&2
    exit 1
  fi
  [[ "${enabled}" == "$1" ]]
}

# Passes the access token to curl on stdin, so the token doesn't appear in the
# process list.
vmm_curl() {
  printf 'Authorization: Bearer %s\nx-goog-user-project: %s\n' \
    "$(gcloud auth print-access-token)" "${GOOGLE_CLOUD_PROJECT_ID}" |
    curl --silent --show-error --max-time 60 --header @- "$@"
}

vmm_base="https://vmmigration.googleapis.com/v1"

wait_vmmigration_op() {
  local op_name="$1"
  [[ -z "${op_name}" ]] && return 0
  local op_json
  local failures=0
  local polls=0
  while ((polls < 360)); do
    polls=$((polls + 1))
    if ! op_json="$(vmm_curl --fail "${vmm_base}/${op_name}")"; then
      failures=$((failures + 1))
      if ((failures >= 6)); then
        echo "Error: Failed to poll Migrate to Virtual Machines operation ${op_name}." >&2
        return 1
      fi
      sleep 5
      continue
    fi
    failures=0
    if [[ "$(jq -r '.done // false' <<<"${op_json}")" == "true" ]]; then
      if [[ "$(jq -r 'has("error")' <<<"${op_json}")" == "true" ]]; then
        echo "Migrate to Virtual Machines operation failed: $(jq -c '.error' <<<"${op_json}")" >&2
        return 1
      fi
      return 0
    fi
    sleep 5
  done
  echo "Error: Migrate to Virtual Machines operation ${op_name} didn't finish in 30 minutes." >&2
  return 1
}

if service_enabled "compute.googleapis.com"; then
  for vm in "${PREFIX}-app" "${PREFIX}-clone"; do
    # Ignore not-found errors when probing whether the VM still exists.
    if gcloud compute instances describe "${vm}" --zone="${ZONE}" --project="${GOOGLE_CLOUD_PROJECT_ID}" >/dev/null 2>&1; then
      gcloud compute instances delete "${vm}" --zone="${ZONE}" --project="${GOOGLE_CLOUD_PROJECT_ID}" --delete-disks=all --quiet
    fi
  done

  # Ignore project-info lookup errors (for example, missing compute metadata
  # permissions) rather than blocking the rest of teardown.
  if gcloud compute project-info describe --project="${GOOGLE_CLOUD_PROJECT_ID}" --format=json 2>/dev/null |
    jq -e '.commonInstanceMetadata.items[]? | select(.key == "windows-startup-script-ps1")' >/dev/null; then
    gcloud compute project-info remove-metadata --keys="windows-startup-script-ps1" --project="${GOOGLE_CLOUD_PROJECT_ID}"
  fi
fi

source_path="projects/${GOOGLE_CLOUD_PROJECT_ID}/locations/${REGION}/sources/${PREFIX}-aws"
source_json=""

if service_enabled "vmmigration.googleapis.com"; then
  source_tmp="$(mktemp)"
  trap 'rm -f "${source_tmp}"' EXIT
  http_code="$(vmm_curl --output "${source_tmp}" --write-out '%{http_code}' "${vmm_base}/${source_path}")"
  if [[ "${http_code}" == "200" ]]; then
    source_json="$(cat "${source_tmp}")"
  elif [[ "${http_code}" != "404" ]]; then
    echo "Error: Failed to query AWS source ${source_path} (HTTP ${http_code}): $(cat "${source_tmp}")" >&2
    exit 1
  fi
fi

if [[ -n "${source_json}" ]]; then
  vms_json="$(vmm_curl --fail "${vmm_base}/${source_path}/migratingVms")"

  while IFS=$'\t' read -r vm_name vm_state; do
    [[ -z "${vm_name}" ]] && continue
    if [[ "${vm_state}" == "ACTIVE" || "${vm_state}" == "FIRST_SYNC" ]]; then
      pause_op="$(vmm_curl --fail --request POST --header "Content-Type: application/json" --data '{}' \
        "${vmm_base}/${vm_name}:pauseMigration" | jq -r '.name // empty')"
      wait_vmmigration_op "${pause_op}"
    fi
    op_name="$(vmm_curl --fail --request DELETE "${vmm_base}/${vm_name}" | jq -r '.name // empty')"
    wait_vmmigration_op "${op_name}"
  done < <(jq -r '.migratingVms[]? | [.name, (.state // "")] | @tsv' <<<"${vms_json}")

  op_name="$(vmm_curl --fail --request DELETE "${vmm_base}/${source_path}" | jq -r '.name // empty')"
  wait_vmmigration_op "${op_name}"
fi

# Migration Center creates the AWS discovery job in Cloud Run with the
# discovery service account.
if service_enabled "run.googleapis.com"; then
  discovery_sa="${PREFIX}-discovery@${GOOGLE_CLOUD_PROJECT_ID}.iam.gserviceaccount.com"
  if jobs_json="$(gcloud run jobs list --region="${REGION}" --project="${GOOGLE_CLOUD_PROJECT_ID}" --format=json)"; then
    while IFS= read -r job; do
      [[ -z "${job}" ]] && continue
      gcloud run jobs delete "${job}" --region="${REGION}" --project="${GOOGLE_CLOUD_PROJECT_ID}" --quiet
    done < <(jq -r --arg sa "${discovery_sa}" '.[] | select(.spec.template.spec.template.spec.serviceAccountName == $sa) | .metadata.name' <<<"${jobs_json}")
  else
    echo "Warning: Failed to list Cloud Run jobs. Delete the Migration Center discovery job manually." >&2
    cleanup_failed=1
  fi
fi

# Deleting the access keys first revokes them even if a later step fails.
for output in discovery_user_name m2vm_user_name; do
  user_name="$(aws_output "${output}")"
  [[ -z "${user_name}" ]] && continue
  if ! key_ids="$(aws iam list-access-keys --profile "${AWS_PROFILE}" --user-name "${user_name}" --query "AccessKeyMetadata[].AccessKeyId" --output text)"; then
    echo "Warning: Failed to list the access keys of ${user_name}. Terraform deletes them with the user." >&2
    continue
  fi
  while IFS= read -r key_id; do
    [[ -z "${key_id}" || "${key_id}" == "None" ]] && continue
    aws iam delete-access-key --profile "${AWS_PROFILE}" --user-name "${user_name}" --access-key-id "${key_id}"
    echo "Deleted access key ${key_id} of ${user_name}."
  done < <(tr '\t' '\n' <<<"${key_ids}")
done

# Read the source volume IDs before terraform/aws destroys the volumes.
volume_filter="$(aws_output volume_ids 'arrays | join(",")')"

if [[ -f "${DEMO_DIR}/terraform/gcp/terraform.tfstate" ]]; then
  terraform -chdir="${DEMO_DIR}/terraform/gcp" destroy -auto-approve -input=false
fi

if service_enabled "compute.googleapis.com"; then
  # Ignore not-found errors when probing whether the certificate still exists.
  if gcloud compute ssl-certificates describe "${PREFIX}-lb-cert" --global --project="${GOOGLE_CLOUD_PROJECT_ID}" >/dev/null 2>&1; then
    gcloud compute ssl-certificates delete "${PREFIX}-lb-cert" --global --project="${GOOGLE_CLOUD_PROJECT_ID}" --quiet
  fi

  if snapshots="$(gcloud compute snapshots list --project="${GOOGLE_CLOUD_PROJECT_ID}" --filter="sourceSnapshotSchedulePolicy~resourcePolicies/${PREFIX}-daily$" --format="value(name)")"; then
    while IFS= read -r snapshot; do
      [[ -z "${snapshot}" ]] && continue
      gcloud compute snapshots delete "${snapshot}" --project="${GOOGLE_CLOUD_PROJECT_ID}" --quiet
    done <<<"${snapshots}"
  else
    echo "Warning: Failed to list snapshots for schedule ${PREFIX}-daily. Delete any remaining demo snapshots manually." >&2
    cleanup_failed=1
  fi

  # Ignore not-found errors when probing whether the snapshot schedule still exists.
  if gcloud compute resource-policies describe "${PREFIX}-daily" --region="${REGION}" --project="${GOOGLE_CLOUD_PROJECT_ID}" >/dev/null 2>&1; then
    if ! gcloud compute resource-policies delete "${PREFIX}-daily" --region="${REGION}" --project="${GOOGLE_CLOUD_PROJECT_ID}" --quiet; then
      echo "Warning: Failed to delete snapshot schedule ${PREFIX}-daily. Detach any remaining disks and delete it manually." >&2
      cleanup_failed=1
    fi
  fi
fi

# Delete EBS snapshots that Migrate to Virtual Machines tagged during
# replication, and any other snapshots of the source volumes. Continue on
# errors so terraform/aws destroy still runs.
raw_snapshots=""
if tagged_snapshots="$(aws ec2 describe-snapshots --profile "${AWS_PROFILE}" --region "${AWS_REGION}" --owner-ids self \
  --filters "Name=tag:m2vm-resource,Values=snapshot" "Name=tag:demo,Values=${PREFIX}" \
  --query "Snapshots[].SnapshotId" --output text)"; then
  raw_snapshots+="${tagged_snapshots}"$'\n'
else
  echo "Warning: Failed to list tagged EBS snapshots. Delete any remaining demo snapshots manually." >&2
  cleanup_failed=1
fi

if [[ -n "${volume_filter}" ]]; then
  if volume_snapshots="$(aws ec2 describe-snapshots --profile "${AWS_PROFILE}" --region "${AWS_REGION}" --owner-ids self \
    --filters "Name=volume-id,Values=${volume_filter}" \
    --query "Snapshots[].SnapshotId" --output text)"; then
    raw_snapshots+="${volume_snapshots}"$'\n'
  else
    echo "Warning: Failed to list EBS snapshots for volumes ${volume_filter}. Delete any remaining demo snapshots manually." >&2
    cleanup_failed=1
  fi
fi

while IFS= read -r snapshot_id; do
  [[ -z "${snapshot_id}" || "${snapshot_id}" == "None" ]] && continue
  if aws ec2 delete-snapshot --profile "${AWS_PROFILE}" --region "${AWS_REGION}" --snapshot-id "${snapshot_id}"; then
    echo "Deleted EBS snapshot ${snapshot_id}."
  else
    echo "Warning: Failed to delete EBS snapshot ${snapshot_id}. Delete it manually." >&2
    cleanup_failed=1
  fi
done < <(printf '%s' "${raw_snapshots}" | tr '\t' '\n' | sort -u)

if [[ -f "${DEMO_DIR}/terraform/aws/terraform.tfstate" ]]; then
  terraform -chdir="${DEMO_DIR}/terraform/aws" destroy -auto-approve -input=false
fi

exit "${cleanup_failed}"
