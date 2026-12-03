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

FROM hashicorp/terraform:1.17.3

ARG PROJECT_SUBDIRECTORY=/app
ENV PROJECT_SUBDIRECTORY=${PROJECT_SUBDIRECTORY}
# Store downloaded provider plugins in /tmp so running the test locally does not
# leave an untracked .terraform directory in the bind-mounted working tree, and
# point HOME to /tmp because the unprivileged nobody user has no writable home
# directory for the Terraform CLI configuration and checkpoint cache.
ENV TF_DATA_DIR=/tmp/.terraform \
    HOME=/tmp
WORKDIR ${PROJECT_SUBDIRECTORY}
# 65534 is the user ID of the unprivileged nobody user in the base image.
USER 65534
ENTRYPOINT ["/bin/ash", "-e", "-x", "-c"]
# Disable backend initialization (-backend=false) so remote backends do not
# require cloud credentials in CI, and enforce that .terraform.lock.hcl matches
# required_providers without modifying the lockfile (-lockfile=readonly).
CMD ["terraform init -backend=false -input=false -no-color -lockfile=readonly && terraform validate -no-color"]
