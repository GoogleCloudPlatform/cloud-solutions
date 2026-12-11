#!/bin/sh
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

set -eu

if [ "$#" -lt 3 ] || [ -z "$1" ] || [ -z "$2" ] || [ -z "$3" ]; then
  echo "Usage: $0 <PROJECT_ID> <REGION> <REPO_ID>" >&2
  exit 1
fi

PROJECT_ID="$1"
REGION="$2"
REPO_ID="$3"

SCRIPT_DIR="$(CDPATH="" cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_ROOT="$(CDPATH="" cd -- "${SCRIPT_DIR}/.." && pwd)"

if [ -n "${GOOGLE_APPLICATION_CREDENTIALS:-}" ] && [ -f "${GOOGLE_APPLICATION_CREDENTIALS}" ]; then
  gcloud auth activate-service-account --key-file="${GOOGLE_APPLICATION_CREDENTIALS}" --quiet
fi

STAGING_DIR="$(mktemp -d "${TMPDIR:-/tmp}/asla-build.XXXXXX")"

# Invoked indirectly via EXIT, INT, and TERM trap handlers.
# shellcheck disable=SC2329
cleanup() {
  if [ -n "${STAGING_DIR:-}" ]; then
    rm -rf -- "${STAGING_DIR}"
    STAGING_DIR=""
  fi
}

trap cleanup EXIT
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

cp -R "${PROJECT_ROOT}/app/." "${STAGING_DIR}/"
rm -rf -- "${STAGING_DIR}/data"
cp -R "${PROJECT_ROOT}/data" "${STAGING_DIR}/data"

# Prune non-runtime artifacts so neither GCS upload nor image receives them.
rm -rf -- "${STAGING_DIR}/tests"
find "${STAGING_DIR}" -type d \( -name '__pycache__' -o -name '.pytest_cache' \) -prune -exec rm -rf -- {} +
find "${STAGING_DIR}" -type f \( -name 'README.md' -o -name '*.pyc' -o -name '*.pyo' \) -exec rm -f -- {} +

IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO_ID}/asla-web-app:latest"

for attempt in 1 2 3; do
  echo "Attempt ${attempt}: Building and pushing ${IMAGE_URI} via Cloud Build..."
  if gcloud builds submit "${STAGING_DIR}" \
    --tag="${IMAGE_URI}" \
    --project="${PROJECT_ID}" \
    --quiet; then
    exit 0
  fi
  sleep 15
done

exit 1
