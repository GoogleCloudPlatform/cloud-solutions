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

FROM python:3.15-slim AS builder

WORKDIR /build
COPY requirements.txt ./
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/python3 -m pip install \
    --no-cache-dir \
    --require-hashes \
    -r requirements.txt

FROM python:3.15-slim

ARG PROJECT_SUBDIRECTORY=/app
ENV PROJECT_SUBDIRECTORY=${PROJECT_SUBDIRECTORY} \
    PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR ${PROJECT_SUBDIRECTORY}

COPY --from=builder /opt/venv /opt/venv

# CI bind-mounts the repository and sets PROJECT_SUBDIRECTORY to this directory
# inside the mount, so the tests run against the working tree. The tests write
# only to temporary directories, so they run as the unprivileged nobody user,
# whose user ID is 65534 in the base image.
USER 65534
ENTRYPOINT ["python3", "-m", "unittest"]
CMD ["discover", "--start-directory", ".", "--pattern", "*_test.py", "--verbose"]
