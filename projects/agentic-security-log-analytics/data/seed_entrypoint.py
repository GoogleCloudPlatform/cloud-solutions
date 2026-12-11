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

"""Cloud Run Job entrypoint seeding Cloud Spanner and BigQuery at deploy."""

import json
import os
import sys

from data.bq_log_seed import seed_bigquery_logs
from data.spanner_seed import seed_spanner


def main() -> int:
    """Runs idempotent Spanner and BigQuery batch seeding."""
    project_id = os.getenv("GCP_PROJECT_ID", "")
    region = os.getenv("GCP_REGION", "us-central1")
    spanner_instance_id = os.getenv(
        "SPANNER_INSTANCE_ID", "asla-spanner-instance"
    )
    spanner_database_id = os.getenv("SPANNER_DATABASE_ID", "thelook-sec-db")
    bigquery_dataset_id = os.getenv("BIGQUERY_DATASET_ID", "asla_security_logs")

    if not project_id:
        print(
            json.dumps(
                {
                    "severity": "ERROR",
                    "event_type": "SEED_JOB_FAILED",
                    "message": "GCP_PROJECT_ID environment variable is empty.",
                }
            ),
            flush=True,
        )
        return 1

    print(
        json.dumps(
            {
                "severity": "INFO",
                "event_type": "SEED_JOB_STARTED",
                "project_id": project_id,
                "region": region,
                "spanner_instance_id": spanner_instance_id,
                "spanner_database_id": spanner_database_id,
                "bigquery_dataset_id": bigquery_dataset_id,
            }
        ),
        flush=True,
    )

    spanner_counts = seed_spanner(
        project_id=project_id,
        instance_id=spanner_instance_id,
        database_id=spanner_database_id,
        clear_alerts=False,
    )
    bq_counts = seed_bigquery_logs(
        project_id=project_id,
        dataset_id=bigquery_dataset_id,
        location=region,
        spanner_instance_id=spanner_instance_id,
        spanner_database_id=spanner_database_id,
    )

    print(
        json.dumps(
            {
                "severity": "INFO",
                "event_type": "SEED_JOB_COMPLETED",
                "spanner_counts": spanner_counts,
                "bigquery_counts": bq_counts,
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
