#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Submits the Hyperdisk Balanced quota increase requests (QIRs) that
# hyperdisk_preflight.py generated for a GKE scale-out plan. The script lists
# every request and submits nothing until an operator types "submit".
#
# hyperdisk_preflight.py renders this template. It replaces each scalar
# placeholder that starts with two at signs with a shell-quoted value, and
# replaces the requests placeholder line with add_request calls whose arguments
# are shell-quoted.
#
# Plan: @@plan_name
# Generated (UTC): @@generated_at
#
# Usage: ./request_quota_increases.sh [--dry-run | --validate-only]
#
# The script runs `gcloud quotas preferences update --allow-missing` with a
# deterministic preference ID for each request, so the first run creates each
# quota preference and later runs update it to the newly calculated value.
# --dry-run prints the commands without calling Google Cloud. --validate-only
# asks the Cloud Quotas API to validate each request without submitting it.
#
# Environment variables:
#   QIR_CONTACT_EMAIL: Contact email that overrides the plan value. Google
#     Cloud uses it for follow-up questions about the requests. Use the address
#     of a Google account with the cloudquotas.quotas.update permission on
#     every project in the plan, not an unprivileged mailing alias. Otherwise,
#     Cloud Quotas denies any request that needs follow-up information.

set -o errexit
set -o nounset
set -o pipefail

DEFAULT_CONTACT_EMAIL=@@contact_email
CONTACT_EMAIL="${QIR_CONTACT_EMAIL:-${DEFAULT_CONTACT_EMAIL}}"
DRY_RUN="false"
VALIDATE_ONLY="false"

PROJECTS=()
REGIONS=()
QUOTA_IDS=()
PREFERRED_VALUES=()
PREFERENCE_IDS=()
JUSTIFICATIONS=()

add_request() {
  PROJECTS+=("$1")
  REGIONS+=("$2")
  QUOTA_IDS+=("$3")
  PREFERRED_VALUES+=("$4")
  PREFERENCE_IDS+=("$5")
  JUSTIFICATIONS+=("$6")
}

load_requests() {
  # hyperdisk_preflight.py replaces the next line with one add_request call for
  # each quota increase request.
  @@requests
}

print_requests() {
  local index
  for index in "${!PROJECTS[@]}"; do
    printf '%s. project=%s region=%s quota_id=%s preferred_value=%s\n' \
      "$((index + 1))" "${PROJECTS[index]}" "${REGIONS[index]}" \
      "${QUOTA_IDS[index]}" "${PREFERRED_VALUES[index]}"
    printf '   justification=%s\n' "${JUSTIFICATIONS[index]}"
  done
}

submit_request() {
  local index="$1"
  # update --allow-missing creates a missing preference and updates an
  # existing one, so reruns converge on the latest value instead of failing.
  # The script never passes the --allow-*-quota-decrease flags, so the Cloud
  # Quotas API keeps rejecting risky quota decreases.
  local -a request_command=(
    gcloud quotas preferences update "${PREFERENCE_IDS[index]}"
    --service=compute.googleapis.com
    --project="${PROJECTS[index]}"
    --quota-id="${QUOTA_IDS[index]}"
    --preferred-value="${PREFERRED_VALUES[index]}"
    --dimensions="region=${REGIONS[index]}"
    --allow-missing
    --justification="${JUSTIFICATIONS[index]}"
  )
  # Cloud Quotas denies a request that needs follow-up information when the
  # contact account lacks cloudquotas.quotas.update on the project.
  if [[ -n "${CONTACT_EMAIL}" ]]; then
    request_command+=(--email="${CONTACT_EMAIL}")
  fi
  if [[ "${VALIDATE_ONLY}" == "true" ]]; then
    request_command+=(--validate-only)
  fi

  if [[ "${DRY_RUN}" == "true" ]]; then
    printf 'DRY RUN:'
    printf ' %q' "${request_command[@]}"
    printf '\n'
    return 0
  fi
  "${request_command[@]}"
}

require_gcloud() {
  if ! command -v gcloud >/dev/null 2>&1; then
    echo "Install the gcloud CLI to submit or validate quota preferences." >&2
    exit 1
  fi
}

confirm_submission() {
  require_gcloud
  if [[ -z "${CONTACT_EMAIL}" ]]; then
    echo "Warning: no contact email. Google Cloud can deny requests that need follow-up information." >&2
  else
    echo "Note: ${CONTACT_EMAIL} must be a Google account with cloudquotas.quotas.update on every project, not an unprivileged mailing alias. Otherwise, Cloud Quotas denies requests that need follow-up information." >&2
  fi
  if [[ ! -t 0 ]]; then
    echo "Refusing: standard input is not a terminal. Run the script in an interactive terminal. The script submitted no quota preferences." >&2
    exit 1
  fi
  local answer
  if ! read -r -p "Type 'submit' to create or update ${#PROJECTS[@]} quota preference(s): " answer; then
    echo "Aborted: no input. The script submitted no quota preferences." >&2
    exit 1
  fi
  if [[ "${answer}" != "submit" ]]; then
    echo "Aborted. The script submitted no quota preferences."
    exit 1
  fi
}

main() {
  local usage="Usage: $0 [--dry-run | --validate-only]"
  if [[ $# -gt 1 ]]; then
    echo "${usage}" >&2
    exit 2
  elif [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN="true"
  elif [[ "${1:-}" == "--validate-only" ]]; then
    VALIDATE_ONLY="true"
  elif [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    echo "${usage}"
    exit 0
  elif [[ $# -gt 0 ]]; then
    echo "${usage}" >&2
    exit 2
  fi

  load_requests
  if [[ ${#PROJECTS[@]} -eq 0 ]]; then
    echo "No quota increase requests to submit."
    exit 0
  fi

  echo "Quota increase requests:"
  print_requests
  # Validation changes nothing in Google Cloud, so only a real submission
  # needs the typed confirmation.
  if [[ "${VALIDATE_ONLY}" == "true" ]]; then
    require_gcloud
  elif [[ "${DRY_RUN}" != "true" ]]; then
    confirm_submission
  fi

  local index
  local -a failed=()
  # Errexit does not apply inside an if condition, so the loop continues after
  # a failed request. This attempts every request, and the check after the
  # loop reports the failed preference IDs and exits with status 1.
  for index in "${!PROJECTS[@]}"; do
    if ! submit_request "${index}"; then
      failed+=("${PREFERENCE_IDS[index]}")
    fi
  done

  if [[ ${#failed[@]} -gt 0 ]]; then
    echo "Failed preference IDs: ${failed[*]}" >&2
    echo "Fix the errors above and rerun the script. Reruns update the existing preferences." >&2
    exit 1
  fi
  # State plainly that a dry run submitted nothing, so that a reader of the
  # output cannot mistake it for a submission.
  if [[ "${DRY_RUN}" == "true" ]]; then
    echo "Dry run: the script submitted no quota preferences."
  elif [[ "${VALIDATE_ONLY}" == "true" ]]; then
    echo "Validation passed: the script submitted no quota preferences."
  else
    echo "Processed ${#PROJECTS[@]} quota preference request(s)."
  fi
}

main "$@"
