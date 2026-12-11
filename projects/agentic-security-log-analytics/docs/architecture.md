# Architecture and Infrastructure Specification

This document details the hybrid telemetry architecture, Argolis IAP versus
Qwiklabs runtime trade-offs, deploy-time seeding lifecycle, and Terraform
resource topology for the **Agentic Security Log Analytics** lab.

## Hybrid telemetry design

Cloud Logging rejects synthetic writes to `cloudaudit.googleapis.com/*` and
restricts backdated ingestion across a 30-day lookback window. To deliver both
historical threat hunting and live alerting in a 60-minute hands-on lab, the
architecture separates telemetry into two aligned streams in the same Google
Cloud region (`var.gcp_region`):

1.  **Historical 30-day stream (`asla_security_logs`):** Terraform creates
    three BigQuery tables (`app_security_events`, `http_request_logs`,
    `spanner_data_access_logs`) and the SQL view `unified_security_telemetry`.
    During `terraform apply`, `google_cloud_run_v2_job.asla_seed_job` runs
    `python3 -m data.seed_entrypoint` to stream deterministic NDJSON files and
    batch-load 49,971 correlated rows (16,657 traces with a strict 1:1:1
    `trace_id` cardinality invariant) using `WRITE_TRUNCATE` (zero streaming
    buffer).
1.  **Live operational stream (`asla-security-bucket` -> `asla_live_logs`):**
    Terraform enables `ADMIN_READ`, `DATA_READ`, and `DATA_WRITE` Data Access
    Audit Logs on `spanner.googleapis.com`, routes live `asla-web-app` Cloud
    Run logs and Cloud Spanner Data Access Audit Logs through
    `asla-security-logs-sink` (same-project Cloud Logging bucket sinks require
    no `writer_identity` IAM binding) into a regional Log Analytics bucket
    (`asla-security-bucket`), and links it to BigQuery as `asla_live_logs`.
    The `_Default` log bucket remains unmodified so Cloud Monitoring Log-based
    Alerts evaluate every incoming log cleanly.

## Qwiklabs versus Argolis IAP runtime parity

| Subsystem | Qwiklabs (`argolis=false`) | CE Argolis (`argolis=true`) |
| :--- | :--- | :--- |
| **Cloud Run ingress auth** | `roles/run.invoker` granted to `allUsers` for 1-click browser access. | `iap_enabled = true`, `launch_stage = "BETA"`, IAP service agent invoker, and `roles/iap.httpsResourceAccessor` for the deploying user plus optional `var.iap_members`. |
| **Deploy-time seeding** | `module.run_seed_job` runs `gcloud run jobs execute asla-seed-job --wait`. | Identical IAM-authenticated Cloud Run Job execution (does not depend on unauthenticated HTTP health checks). |
| **Alert feed into `/simulator`** | Cloud Monitoring `pubsub` channel -> `asla-alerts-sub` -> Cloud Run pulls on `GET /api/alerts/feed` and upserts into Spanner `alert_incidents`. | Identical outbound IAM pull (avoids IAP blocking inbound unauthenticated Cloud Monitoring webhooks). |
| **Simulator HTTP dispatch** | Dispatches over HTTPS to the server-pinned `SIMULATOR_TARGET_HOST` (`asla-web-app-<project_number>.<region>.run.app`), falling back locally to a strict host allowlist (`*.run.app` over HTTPS only, `localhost`, `127.0.0.1`). | Dispatches against `http://127.0.0.1:$PORT` container loopback (`ENABLE_IAP=true`) to bypass IAP login redirects. |
| **`run.googleapis.com/requests` parity** | Individual simulated sub-requests traverse Google Front End and generate HTTP request logs. | Simulated sub-requests bypass Google Front End (no per-sub-request `run.googleapis.com/requests` entries); `stdout` security logs and Cloud Spanner `data_access` audit logs remain 100% identical and fire both LQL alerts. |

## Non-circular Terraform build and seed lifecycle

Reusing the Cloud Run application container image for deploy-time seeding
requires a strict acyclic execution order in `main.tf`:

1.  **API enablement and IAM:** `google_project_service.apis` enables all
    required services and `google_project_service_identity.cloudbuild_sa`
    provisions the Cloud Build service identity;
    `time_sleep.wait_for_default_sas` waits 30 seconds before binding
    `@cloudbuild.gserviceaccount.com` and
    `-compute@developer.gserviceaccount.com` roles, followed by
    `time_sleep.wait_for_iam` (20 seconds) for IAM propagation.
1.  **Container image build (`module.build_image`):** `scripts/qwiklab.sh`
    stages `app/.` and `data/` into an isolated temporary directory
    (`mktemp -d`), prunes non-runtime files (mirrored by `app/.dockerignore`),
    submits a Cloud Build job pushing `asla-web-app:latest` to Artifact
    Registry, and cleans up the staging directory on `EXIT`/`INT`/`TERM`.
1.  **Compute and data provisioning:** `google_cloud_run_v2_service.asla_app`
    (pinned to `max_instance_count = 1`, `max_instance_request_concurrency = 80`
    so the 120-second ATO counter and telemetry ring buffer never split across
    containers) and `google_cloud_run_v2_job.asla_seed_job` (overriding
    `command = ["python3", "-m", "data.seed_entrypoint"]` and `args = []`)
    depend on `module.build_image`, Cloud Spanner, and BigQuery tables.
1.  **Deploy-time seeding (`module.run_seed_job`):** `scripts/run_seed_job.sh`
    runs `gcloud run jobs execute asla-seed-job --wait` after `asla_seed_job`
    exists, ensuring Scenario 1 data is ready before `terraform apply` exits.

## Conversational Analytics Data Agent lifecycle

`google_gemini_data_analytics_data_agent.soc_analyst` (`provider = google-beta`,
`location = "global"`) configures `data_analytics_agent.published_context` with
SOC system instructions, field descriptions, security glossary terms, and three
verified SQL queries for SQLi, ATO, and IDOR. Because deleting a Data Agent
soft-deletes it for 30 days and locks reuse of its `data_agent_id`, Terraform
appends a `random_id` hex suffix (`asla-soc-analyst-<hex>`) so Argolis
`terraform destroy` and re-apply cycles succeed cleanly.

## Terraform resource map

| Resource | Purpose |
| :--- | :--- |
| `google_spanner_instance.asla_instance` & `google_spanner_database.thelook_sec_db` | Standard 100-PU Spanner database with 5 operational/alert tables. |
| `google_project_iam_audit_config.spanner_data_access` | Enables `ADMIN_READ`, `DATA_READ`, and `DATA_WRITE` Spanner audit logs. |
| `google_logging_project_bucket_config.asla_security_bucket` | Regional 30-day Log Analytics bucket (`enable_analytics = true`). |
| `google_logging_project_sink.asla_security_logs` | Routes Cloud Run + Spanner `data_access` logs into `asla-security-bucket`. |
| `google_logging_linked_dataset.asla_live_logs` | Exposes live Log Analytics bucket tables to BigQuery Studio. |
| `google_bigquery_dataset.security_logs` & `unified_security_telemetry` | 30-day historical log tables and 1:1:1 unified SQL view. |
| `google_gemini_data_analytics_data_agent.soc_analyst` | Published BigQuery Conversational Analytics SOC analyst agent. |
| `google_pubsub_topic.alert_incidents` & `google_monitoring_notification_channel.simulator_alerts_pubsub` | IAP-safe Pub/Sub alert channel with `gcp-sa-monitoring-notification` publisher IAM. |
| `google_cloud_run_v2_service.asla_app` & `google_cloud_run_v2_job.asla_seed_job` | Web storefront/simulator runtime and deploy-time batch seeding job. |
