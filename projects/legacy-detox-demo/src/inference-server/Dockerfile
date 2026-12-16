# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

FROM python:3.14-slim-bookworm AS builder

WORKDIR /app

COPY requirements.txt /app/requirements.txt

RUN pip install --no-cache-dir --require-hashes --prefix=/install -r /app/requirements.txt

FROM python:3.14-slim-bookworm

# Standard environment variables for Python
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# NOTE: Java (OpenJDK) is no longer required!
# By moving to a pure Python/Numpy serving model, we have eliminated the JVM dependency,
# shrinking the Docker image by hundreds of megabytes and simplifying the stack.

# Create an unprivileged user to run the application
RUN useradd --create-home --no-log-init --uid 1000 --shell /sbin/nologin appuser

# Set up work directory
WORKDIR /app

# Copy installed Python packages and binaries from builder stage
COPY --from=builder /install /usr/local

# Copy application files
COPY --chown=1000:1000 main.py /app/main.py

USER 1000

# Expose port 8080 for Gemini Enterprise Agent Platform routing
EXPOSE 8080

# Run Uvicorn server bound to port 8080
ENTRYPOINT ["uvicorn", "main:app"]
CMD ["--host", "0.0.0.0", "--port", "8080"]
