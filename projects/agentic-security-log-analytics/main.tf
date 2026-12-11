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

data "external" "gcloud_project" {
  count   = var.gcp_project_id == "" ? 1 : 0
  program = ["sh", "-c", "echo \"{\\\"project\\\": \\\"$(gcloud config get-value project 2>/dev/null || true)\\\"}\""]
}

locals {
  gcp_project_id = var.gcp_project_id != "" ? var.gcp_project_id : data.external.gcloud_project[0].result["project"]
  enable_iap     = var.argolis || var.enable_iap

  base_apis = [
    "spanner.googleapis.com",
    "bigquery.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "pubsub.googleapis.com",
    "run.googleapis.com",
    "cloudbuild.googleapis.com",
    "compute.googleapis.com", # Required for Cloud Build default Compute SA; no VMs created
    "artifactregistry.googleapis.com",
    "iam.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "storage.googleapis.com",
    "geminidataanalytics.googleapis.com",
    "cloudaicompanion.googleapis.com",
  ]
  enabled_apis = local.enable_iap ? concat(local.base_apis, ["iap.googleapis.com"]) : local.base_apis

  spanner_ddl_statements = [
    for stmt in split(";", replace(file("${path.module}/data/spanner_schema.sql"), "/(?m)^--.*$/", "")) :
    trimspace(stmt)
    if trimspace(stmt) != ""
  ]

  app_build_triggers = {
    dockerfile_hash     = filesha256("${path.module}/app/Dockerfile")
    dockerignore_hash   = filesha256("${path.module}/app/.dockerignore")
    requirements_hash   = filesha256("${path.module}/app/requirements.txt")
    app_init_hash       = filesha256("${path.module}/app/__init__.py")
    main_py_hash        = filesha256("${path.module}/app/main.py")
    services_init_hash  = filesha256("${path.module}/app/services/__init__.py")
    log_emitter_hash    = filesha256("${path.module}/app/services/log_emitter.py")
    spanner_cli_hash    = filesha256("${path.module}/app/services/spanner_client.py")
    alert_feed_hash     = filesha256("${path.module}/app/services/alert_feed.py")
    attack_runner_hash  = filesha256("${path.module}/app/services/attack_runner.py")
    shop_html_hash      = filesha256("${path.module}/app/frontend/shop.html")
    sim_html_hash       = filesha256("${path.module}/app/frontend/simulator.html")
    shop_js_hash        = filesha256("${path.module}/app/frontend/static/shop.js")
    sim_js_hash         = filesha256("${path.module}/app/frontend/static/simulator.js")
    products_img_hash   = sha256(join(",", [for f in fileset("${path.module}/app/frontend/static/products", "*.png") : filesha256("${path.module}/app/frontend/static/products/${f}")]))
    data_init_hash      = filesha256("${path.module}/data/__init__.py")
    spanner_schema_hash = filesha256("${path.module}/data/spanner_schema.sql")
    bq_schema_hash      = filesha256("${path.module}/data/bigquery_schema.sql")
    spanner_seed_hash   = filesha256("${path.module}/data/spanner_seed.py")
    bq_seed_hash        = filesha256("${path.module}/data/bq_log_seed.py")
    seed_entry_hash     = filesha256("${path.module}/data/seed_entrypoint.py")
    qwiklab_sh_hash     = filesha256("${path.module}/scripts/qwiklab.sh")
  }

  seed_run_triggers = {
    spanner_schema_hash = filesha256("${path.module}/data/spanner_schema.sql")
    spanner_seed_hash   = filesha256("${path.module}/data/spanner_seed.py")
    bq_seed_hash        = filesha256("${path.module}/data/bq_log_seed.py")
    seed_entry_hash     = filesha256("${path.module}/data/seed_entrypoint.py")
    run_seed_sh_hash    = filesha256("${path.module}/scripts/run_seed_job.sh")
  }
}

resource "google_project_service" "apis" {
  for_each           = toset(local.enabled_apis)
  project            = local.gcp_project_id
  service            = each.key
  disable_on_destroy = false
}

data "google_project" "current" {
  project_id = local.gcp_project_id
  depends_on = [google_project_service.apis]
}

data "google_client_openid_userinfo" "me" {
  count = local.enable_iap ? 1 : 0
}

# 1. Cloud Spanner Operational Instance, Database, and Data Access Audit Logs
resource "google_spanner_instance" "asla_instance" {
  name                         = var.spanner_instance_id
  config                       = "regional-${var.gcp_region}"
  display_name                 = "Agentic Security Log Lab"
  edition                      = "STANDARD"
  processing_units             = 100
  project                      = local.gcp_project_id
  force_destroy                = true
  default_backup_schedule_type = "NONE"

  depends_on = [google_project_service.apis]
}

resource "google_spanner_database" "thelook_sec_db" {
  instance            = google_spanner_instance.asla_instance.name
  name                = var.spanner_database_id
  project             = local.gcp_project_id
  ddl                 = local.spanner_ddl_statements
  deletion_protection = false
}

resource "google_project_iam_audit_config" "spanner_data_access" {
  project = local.gcp_project_id
  service = "spanner.googleapis.com"

  audit_log_config {
    log_type = "ADMIN_READ"
  }
  audit_log_config {
    log_type = "DATA_READ"
  }
  audit_log_config {
    log_type = "DATA_WRITE"
  }

  depends_on = [google_project_service.apis]
}

# 2. Cloud Logging Log Analytics Bucket, Sink, and BigQuery Linked Dataset
resource "google_logging_project_bucket_config" "asla_security_bucket" {
  project          = local.gcp_project_id
  location         = var.gcp_region
  bucket_id        = "asla-security-bucket"
  retention_days   = 30
  enable_analytics = true
  description      = "Log Analytics bucket for live Cloud Run and Cloud Spanner security logs"

  depends_on = [google_project_service.apis]
}

resource "google_logging_project_sink" "asla_security_logs" {
  name                   = "asla-security-logs-sink"
  project                = local.gcp_project_id
  destination            = "logging.googleapis.com/projects/${local.gcp_project_id}/locations/${var.gcp_region}/buckets/${google_logging_project_bucket_config.asla_security_bucket.bucket_id}"
  filter                 = "(resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"asla-web-app\") OR (log_id(\"cloudaudit.googleapis.com/data_access\") AND protoPayload.serviceName=\"spanner.googleapis.com\")"
  unique_writer_identity = true

  depends_on = [google_logging_project_bucket_config.asla_security_bucket]
}

# Same-project Cloud Logging bucket sinks require no writer_identity IAM grant.
resource "google_logging_linked_dataset" "asla_live_logs" {
  link_id     = var.live_logs_dataset_id
  bucket      = google_logging_project_bucket_config.asla_security_bucket.bucket_id
  location    = var.gcp_region
  parent      = "projects/${local.gcp_project_id}"
  description = "Linked BigQuery dataset exposing live Cloud Run and Spanner security logs"

  depends_on = [
    google_logging_project_bucket_config.asla_security_bucket,
    google_logging_project_sink.asla_security_logs,
  ]
}

# 3. BigQuery 30-Day Historical Security Telemetry Dataset, Tables, and View
resource "google_bigquery_dataset" "security_logs" {
  dataset_id                 = var.bigquery_dataset_id
  friendly_name              = "Agentic Security Log Analytics (30-Day)"
  description                = "30 days of correlated Cloud Run application, HTTP, and Cloud Spanner audit telemetry"
  location                   = var.gcp_region
  project                    = local.gcp_project_id
  delete_contents_on_destroy = true

  depends_on = [google_project_service.apis]
}

resource "google_bigquery_table" "app_security_events" {
  dataset_id          = google_bigquery_dataset.security_logs.dataset_id
  table_id            = "app_security_events"
  project             = local.gcp_project_id
  deletion_protection = false
  description         = "30 days of structured Cloud Run application security events"

  schema = jsonencode([
    { name = "event_timestamp", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "trace_id", type = "STRING", mode = "REQUIRED" },
    { name = "severity", type = "STRING", mode = "REQUIRED" },
    { name = "event_type", type = "STRING", mode = "REQUIRED" },
    { name = "attack_category", type = "STRING", mode = "REQUIRED" },
    { name = "http_method", type = "STRING", mode = "REQUIRED" },
    { name = "request_path", type = "STRING", mode = "REQUIRED" },
    { name = "query_string", type = "STRING", mode = "NULLABLE" },
    { name = "http_status", type = "INT64", mode = "REQUIRED" },
    { name = "client_ip", type = "STRING", mode = "REQUIRED" },
    { name = "geo_country", type = "STRING", mode = "REQUIRED" },
    { name = "user_agent", type = "STRING", mode = "REQUIRED" },
    { name = "session_user_id", type = "INT64", mode = "NULLABLE" },
    { name = "target_user_id", type = "INT64", mode = "NULLABLE" },
    { name = "resource_owner_id", type = "INT64", mode = "NULLABLE" },
    { name = "is_cross_account_access", type = "BOOL", mode = "REQUIRED" },
    { name = "target_order_id", type = "INT64", mode = "NULLABLE" },
    { name = "error_message", type = "STRING", mode = "NULLABLE" },
    { name = "raw_payload", type = "STRING", mode = "NULLABLE" },
  ])
}

resource "google_bigquery_table" "spanner_data_access_logs" {
  dataset_id          = google_bigquery_dataset.security_logs.dataset_id
  table_id            = "spanner_data_access_logs"
  project             = local.gcp_project_id
  deletion_protection = false
  description         = "30 days of simulated Cloud Spanner Data Access Audit Logs"

  schema = jsonencode([
    { name = "event_timestamp", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "trace_id", type = "STRING", mode = "REQUIRED" },
    { name = "log_name", type = "STRING", mode = "REQUIRED" },
    { name = "service_name", type = "STRING", mode = "REQUIRED" },
    { name = "method_name", type = "STRING", mode = "REQUIRED" },
    { name = "principal_email", type = "STRING", mode = "REQUIRED" },
    { name = "caller_ip", type = "STRING", mode = "REQUIRED" },
    { name = "database_resource", type = "STRING", mode = "REQUIRED" },
    { name = "sql_text", type = "STRING", mode = "REQUIRED" },
    { name = "status_code", type = "INT64", mode = "REQUIRED" },
    { name = "status_message", type = "STRING", mode = "NULLABLE" },
    { name = "rows_returned", type = "INT64", mode = "NULLABLE" },
    { name = "latency_ms", type = "FLOAT64", mode = "REQUIRED" },
  ])
}

resource "google_bigquery_table" "http_request_logs" {
  dataset_id          = google_bigquery_dataset.security_logs.dataset_id
  table_id            = "http_request_logs"
  project             = local.gcp_project_id
  deletion_protection = false
  description         = "30 days of Cloud Run HTTP request logs"

  schema = jsonencode([
    { name = "event_timestamp", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "trace_id", type = "STRING", mode = "REQUIRED" },
    { name = "request_method", type = "STRING", mode = "REQUIRED" },
    { name = "request_url", type = "STRING", mode = "REQUIRED" },
    { name = "status", type = "INT64", mode = "REQUIRED" },
    { name = "response_size_bytes", type = "INT64", mode = "REQUIRED" },
    { name = "user_agent", type = "STRING", mode = "REQUIRED" },
    { name = "remote_ip", type = "STRING", mode = "REQUIRED" },
    { name = "latency_ms", type = "FLOAT64", mode = "REQUIRED" },
  ])
}

resource "google_bigquery_table" "unified_security_telemetry" {
  dataset_id          = google_bigquery_dataset.security_logs.dataset_id
  table_id            = "unified_security_telemetry"
  project             = local.gcp_project_id
  deletion_protection = false
  description         = "Unified view joining application, HTTP, and Spanner audit logs on trace_id"

  view {
    use_legacy_sql = false
    query          = <<-EOF
      SELECT
        a.event_timestamp,
        a.trace_id,
        a.severity,
        a.event_type,
        a.attack_category,
        a.http_method,
        a.request_path,
        a.query_string,
        a.http_status,
        a.client_ip,
        a.geo_country,
        a.user_agent,
        a.session_user_id,
        a.target_user_id,
        a.resource_owner_id,
        a.is_cross_account_access,
        a.target_order_id,
        a.error_message,
        h.request_url,
        h.response_size_bytes,
        s.method_name AS spanner_method,
        s.sql_text AS spanner_sql_text,
        s.status_code AS spanner_status_code,
        s.status_message AS spanner_status_message,
        s.rows_returned,
        COALESCE(s.latency_ms, h.latency_ms) AS latency_ms
      FROM `${local.gcp_project_id}.${google_bigquery_dataset.security_logs.dataset_id}.${google_bigquery_table.app_security_events.table_id}` AS a
      LEFT JOIN `${local.gcp_project_id}.${google_bigquery_dataset.security_logs.dataset_id}.${google_bigquery_table.http_request_logs.table_id}` AS h
        ON a.trace_id = h.trace_id
      LEFT JOIN `${local.gcp_project_id}.${google_bigquery_dataset.security_logs.dataset_id}.${google_bigquery_table.spanner_data_access_logs.table_id}` AS s
        ON a.trace_id = s.trace_id
    EOF
  }
}

# 4. BigQuery Conversational Analytics Data Agent (Decision 3B)
resource "random_id" "agent_suffix" {
  byte_length = 3
}

resource "google_gemini_data_analytics_data_agent" "soc_analyst" {
  provider      = google-beta
  project       = local.gcp_project_id
  location      = "global"
  data_agent_id = "${var.data_agent_id}-${random_id.agent_suffix.hex}"
  display_name  = "SOC Security Log Analyst Agent"
  description   = "Governed BigQuery Conversational Analytics agent for investigating SQLi, ATO, and IDOR security telemetry."

  labels = {
    lab = "agentic-security-log-analytics"
  }

  data_analytics_agent {
    published_context {
      system_instruction = <<-EOF
        You are a senior Security Operations Center (SOC) threat-hunting analyst
        investigating 30 days of unified Google Cloud security telemetry in
        ${google_bigquery_dataset.security_logs.dataset_id}.${google_bigquery_table.unified_security_telemetry.table_id}.
        Always inspect spanner_sql_text and spanner_status_code (3 =
        INVALID_ARGUMENT) for SQL injection, correlate AUTH_FAILURE bursts with
        AUTH_SUCCESS and SENSITIVE_PROFILE_CHANGE grouped by client_ip,
        geo_country, and target_user_id for Account Takeover (ATO), and check
        is_cross_account_access = TRUE for Broken Access Control / IDOR.
      EOF

      datasource_references {
        bq {
          table_references {
            project_id = local.gcp_project_id
            dataset_id = google_bigquery_dataset.security_logs.dataset_id
            table_id   = google_bigquery_table.unified_security_telemetry.table_id

            schema {
              description  = "Unified 30-day security telemetry joining Cloud Run app logs, HTTP logs, and Spanner Data Access Audit Logs on trace_id."
              display_name = "Unified Security Telemetry"
              synonyms     = ["security logs", "telemetry", "audit logs"]
              tags         = ["security", "soc", "spanner", "cloud-run"]

              fields {
                name        = "client_ip"
                type        = "STRING"
                description = "Source IP address observed for the incoming request."
                mode        = "REQUIRED"
                synonyms    = ["attacker ip", "source ip"]
                tags        = ["network"]
                category    = "DIMENSION"
              }

              fields {
                name        = "event_type"
                type        = "STRING"
                description = "Structured application security event type (AUTH_FAILURE, AUTH_SUCCESS, CREDENTIAL_STUFFING_DETECTED, SENSITIVE_PROFILE_CHANGE, PRODUCT_SEARCH, SQL_EXECUTION_ERROR, ORDER_ACCESS, PII_RECORD_ACCESS)."
                mode        = "REQUIRED"
                synonyms    = ["event", "action"]
                tags        = ["security"]
                category    = "DIMENSION"
              }

              fields {
                name        = "spanner_sql_text"
                type        = "STRING"
                description = "Executed Cloud Spanner SQL statement captured in protoPayload.request.sql."
                mode        = "NULLABLE"
                synonyms    = ["sql query", "executed sql"]
                tags        = ["spanner", "sqli"]
                category    = "DIMENSION"
              }

              fields {
                name        = "spanner_status_code"
                type        = "INT64"
                description = "gRPC status code returned by Cloud Spanner (0 = OK, 3 = INVALID_ARGUMENT syntax/type error)."
                mode        = "NULLABLE"
                synonyms    = ["grpc status", "error code"]
                tags        = ["spanner", "sqli"]
                category    = "DIMENSION"
              }

              fields {
                name        = "is_cross_account_access"
                type        = "BOOL"
                description = "True when authenticated session_user_id accessed a resource owned by a different resource_owner_id (IDOR)."
                mode        = "REQUIRED"
                synonyms    = ["idor", "unauthorized access"]
                tags        = ["idor", "access-control"]
                category    = "DIMENSION"
              }
            }
          }
        }
      }

      options {
        model = "LATEST_GA_MODEL"
        analysis {
          python {
            enabled = true
          }
        }
        datasource {
          big_query_max_billed_bytes = 1000000000
        }
      }

      example_queries {
        natural_language_question = "Show SQL injection attempts and Spanner INVALID_ARGUMENT errors in the last 30 days."
        sql_query                 = "SELECT event_timestamp, client_ip, user_agent, request_path, spanner_sql_text, spanner_status_code, spanner_status_message, rows_returned FROM `${local.gcp_project_id}.${google_bigquery_dataset.security_logs.dataset_id}.${google_bigquery_table.unified_security_telemetry.table_id}` WHERE REGEXP_CONTAINS(spanner_sql_text, r'(?i)(\\bUNION\\s+(ALL\\s+)?SELECT\\b|\\bOR\\s+[\\x27\"]?1[\\x27\"]?\\s*=\\s*[\\x27\"]?1|\\bINFORMATION_SCHEMA\\b|\\bSPANNER_SYS\\b|--|/\\*)') OR spanner_status_code = 3 ORDER BY event_timestamp DESC"
      }

      example_queries {
        natural_language_question = "Find accounts with at least 15 failed logins followed by a successful login and sensitive profile change."
        sql_query                 = "SELECT client_ip, geo_country, target_user_id, COUNTIF(event_type = 'AUTH_FAILURE') AS failed_logins, COUNTIF(event_type = 'AUTH_SUCCESS') AS successful_logins, COUNTIF(event_type = 'SENSITIVE_PROFILE_CHANGE') AS profile_changes, MIN(event_timestamp) AS first_seen, MAX(event_timestamp) AS last_seen FROM `${local.gcp_project_id}.${google_bigquery_dataset.security_logs.dataset_id}.${google_bigquery_table.unified_security_telemetry.table_id}` WHERE event_type IN ('AUTH_FAILURE', 'AUTH_SUCCESS', 'SENSITIVE_PROFILE_CHANGE') GROUP BY client_ip, geo_country, target_user_id HAVING failed_logins >= 15 AND successful_logins >= 1 ORDER BY failed_logins DESC"
      }

      example_queries {
        natural_language_question = "Which authenticated session_user_id scraped orders or PII belonging to other customers (IDOR)?"
        sql_query                 = "SELECT session_user_id, client_ip, user_agent, COUNT(*) AS unauthorized_access_count, COUNT(DISTINCT resource_owner_id) AS distinct_victims_scraped, COUNT(DISTINCT target_order_id) AS distinct_orders_scraped FROM `${local.gcp_project_id}.${google_bigquery_dataset.security_logs.dataset_id}.${google_bigquery_table.unified_security_telemetry.table_id}` WHERE is_cross_account_access = TRUE AND session_user_id IS NOT NULL GROUP BY session_user_id, client_ip, user_agent ORDER BY unauthorized_access_count DESC"
      }

      glossary_terms {
        display_name = "SQL Injection (SQLi)"
        description  = "Malicious SQL payloads injected into /api/products/search, evidenced by UNION SELECT, OR 1=1, INFORMATION_SCHEMA, or Spanner status code 3 (INVALID_ARGUMENT)."
        labels       = ["sqli", "spanner"]
      }

      glossary_terms {
        display_name = "Account Takeover (ATO)"
        description  = "High-frequency AUTH_FAILURE credential stuffing followed by AUTH_SUCCESS and a SENSITIVE_PROFILE_CHANGE DML UPDATE on users."
        labels       = ["ato", "authentication"]
      }

      glossary_terms {
        display_name = "Insecure Direct Object Reference (IDOR)"
        description  = "Horizontal privilege escalation where is_cross_account_access is TRUE (session_user_id != resource_owner_id) across orders or PII endpoints."
        labels       = ["idor", "access-control"]
      }
    }
  }

  depends_on = [
    google_project_service.apis,
    google_bigquery_table.unified_security_telemetry,
  ]
}

# 5. Pub/Sub Cloud Monitoring Alert Channel (Decision 1B)
resource "google_pubsub_topic" "alert_incidents" {
  name    = "asla-monitoring-alerts"
  project = local.gcp_project_id

  depends_on = [google_project_service.apis]
}

resource "google_pubsub_subscription" "alert_incidents_sub" {
  name                       = "asla-alerts-sub"
  topic                      = google_pubsub_topic.alert_incidents.name
  project                    = local.gcp_project_id
  ack_deadline_seconds       = 20
  message_retention_duration = "86400s"
}

resource "google_project_service_identity" "monitoring_sa" {
  provider   = google-beta
  project    = local.gcp_project_id
  service    = "monitoring.googleapis.com"
  depends_on = [google_project_service.apis]
}

resource "time_sleep" "wait_for_monitoring_sa" {
  create_duration = "15s"
  depends_on      = [google_project_service_identity.monitoring_sa]
}

resource "google_pubsub_topic_iam_member" "monitoring_pubsub_publisher" {
  project    = local.gcp_project_id
  topic      = google_pubsub_topic.alert_incidents.name
  role       = "roles/pubsub.publisher"
  member     = "serviceAccount:${google_project_service_identity.monitoring_sa.email}"
  depends_on = [time_sleep.wait_for_monitoring_sa]
}

resource "time_sleep" "wait_for_monitoring_pubsub_iam" {
  create_duration = "20s"
  depends_on      = [google_pubsub_topic_iam_member.monitoring_pubsub_publisher]
}

resource "google_monitoring_notification_channel" "simulator_alerts_pubsub" {
  display_name = "asla-simulator-alerts-pubsub"
  type         = "pubsub"
  project      = local.gcp_project_id

  labels = {
    topic = google_pubsub_topic.alert_incidents.id
  }

  depends_on = [time_sleep.wait_for_monitoring_pubsub_iam]
}

# 6. Artifact Registry, Service Accounts, and Cloud Build Image Pipeline
resource "google_artifact_registry_repository" "asla_repo" {
  location      = var.gcp_region
  repository_id = "asla-repo"
  description   = "Container repository for Agentic Security Log Analytics Cloud Run app and seed job"
  format        = "DOCKER"
  project       = local.gcp_project_id

  depends_on = [google_project_service.apis]
}

resource "google_service_account" "asla_app_sa" {
  account_id   = "asla-app-sa"
  display_name = "Agentic Security Log Analytics Runtime Service Account"
  project      = local.gcp_project_id

  depends_on = [google_project_service.apis]
}

resource "google_project_iam_member" "asla_app_sa_roles" {
  for_each = toset([
    "roles/spanner.databaseUser",
    "roles/bigquery.dataEditor",
    "roles/bigquery.jobUser",
    "roles/pubsub.subscriber",
    "roles/logging.logWriter",
  ])

  project = local.gcp_project_id
  role    = each.key
  member  = "serviceAccount:${google_service_account.asla_app_sa.email}"
}

resource "google_project_service_identity" "cloudbuild_sa" {
  provider   = google-beta
  project    = local.gcp_project_id
  service    = "cloudbuild.googleapis.com"
  depends_on = [google_project_service.apis]
}

resource "time_sleep" "wait_for_default_sas" {
  create_duration = "30s"

  depends_on = [
    google_project_service.apis,
    google_project_service_identity.cloudbuild_sa,
  ]
}

resource "google_project_iam_member" "cloudbuild_sa_roles" {
  for_each = toset([
    "roles/artifactregistry.writer",
    "roles/storage.admin",
    "roles/logging.logWriter",
  ])

  project    = local.gcp_project_id
  role       = each.key
  member     = "serviceAccount:${data.google_project.current.number}@cloudbuild.gserviceaccount.com"
  depends_on = [time_sleep.wait_for_default_sas]
}

resource "google_project_iam_member" "compute_sa_build_roles" {
  for_each = toset([
    "roles/artifactregistry.writer",
    "roles/storage.admin",
    "roles/logging.logWriter",
    "roles/cloudbuild.builds.editor",
  ])

  project    = local.gcp_project_id
  role       = each.key
  member     = "serviceAccount:${data.google_project.current.number}-compute@developer.gserviceaccount.com"
  depends_on = [time_sleep.wait_for_default_sas]
}

resource "time_sleep" "wait_for_iam" {
  create_duration = "20s"

  depends_on = [
    google_artifact_registry_repository.asla_repo,
    google_project_iam_member.cloudbuild_sa_roles,
    google_project_iam_member.compute_sa_build_roles,
  ]
}

module "build_image" {
  source  = "terraform-google-modules/gcloud/google"
  version = "~> 4.0"

  platform                 = "linux"
  skip_download            = false
  upgrade                  = false
  gcloud_sdk_version       = "500.0.0"
  service_account_key_file = var.service_account_key_file
  module_depends_on        = [time_sleep.wait_for_iam]

  create_cmd_triggers   = local.app_build_triggers
  create_cmd_entrypoint = "chmod +x ${path.module}/scripts/qwiklab.sh;${path.module}/scripts/qwiklab.sh"
  create_cmd_body       = "${local.gcp_project_id} ${var.gcp_region} ${google_artifact_registry_repository.asla_repo.repository_id}"
}

# 7. Cloud Run v2 Service (UI 1 /shop, UI 2 /simulator, /api/*)
resource "google_cloud_run_v2_service" "asla_app" {
  provider            = google-beta
  name                = "asla-web-app"
  location            = var.gcp_region
  project             = local.gcp_project_id
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_ALL"
  launch_stage        = local.enable_iap ? "BETA" : "GA"
  iap_enabled         = local.enable_iap

  template {
    service_account                  = google_service_account.asla_app_sa.email
    max_instance_request_concurrency = 80

    # Pin max_instance_count = 1 so the 120s ATO counter and /api/telemetry/recent
    # ring buffer stay coherent during high-rate simulated attack bursts.
    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }

    containers {
      image = "${var.gcp_region}-docker.pkg.dev/${local.gcp_project_id}/${google_artifact_registry_repository.asla_repo.repository_id}/asla-web-app:latest"

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
      }

      env {
        name  = "GCP_PROJECT_ID"
        value = local.gcp_project_id
      }
      env {
        name  = "GCP_REGION"
        value = var.gcp_region
      }
      env {
        name  = "SPANNER_INSTANCE_ID"
        value = google_spanner_instance.asla_instance.name
      }
      env {
        name  = "SPANNER_DATABASE_ID"
        value = google_spanner_database.thelook_sec_db.name
      }
      env {
        name  = "BIGQUERY_DATASET_ID"
        value = google_bigquery_dataset.security_logs.dataset_id
      }
      env {
        name  = "LIVE_LOGS_DATASET_ID"
        value = google_logging_linked_dataset.asla_live_logs.link_id
      }
      env {
        name  = "DATA_AGENT_ID"
        value = google_gemini_data_analytics_data_agent.soc_analyst.data_agent_id
      }
      env {
        name  = "PUBSUB_ALERT_SUBSCRIPTION"
        value = google_pubsub_subscription.alert_incidents_sub.name
      }
      env {
        name  = "ENABLE_IAP"
        value = tostring(local.enable_iap)
      }
      env {
        name  = "SIMULATOR_TARGET_HOST"
        value = "asla-web-app-${data.google_project.current.number}.${var.gcp_region}.run.app"
      }
      env {
        name  = "APP_BUILD_HASH"
        value = "${module.build_image.wait}-${sha256(jsonencode(local.app_build_triggers))}"
      }
    }
  }

  depends_on = [
    module.build_image,
    google_spanner_database.thelook_sec_db,
    google_bigquery_table.unified_security_telemetry,
    google_pubsub_subscription.alert_incidents_sub,
    google_project_iam_member.asla_app_sa_roles,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "public_invoker" {
  count    = local.enable_iap ? 0 : 1
  project  = google_cloud_run_v2_service.asla_app.project
  location = google_cloud_run_v2_service.asla_app.location
  name     = google_cloud_run_v2_service.asla_app.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

resource "google_project_service_identity" "iap_sa" {
  count      = local.enable_iap ? 1 : 0
  provider   = google-beta
  project    = local.gcp_project_id
  service    = "iap.googleapis.com"
  depends_on = [google_project_service.apis]
}

resource "google_cloud_run_v2_service_iam_member" "iap_service_agent_invoker" {
  count    = local.enable_iap ? 1 : 0
  project  = google_cloud_run_v2_service.asla_app.project
  location = google_cloud_run_v2_service.asla_app.location
  name     = google_cloud_run_v2_service.asla_app.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_project_service_identity.iap_sa[0].email}"
}

resource "google_cloud_run_v2_service_iam_member" "iap_caller_invoker" {
  count    = local.enable_iap ? 1 : 0
  project  = google_cloud_run_v2_service.asla_app.project
  location = google_cloud_run_v2_service.asla_app.location
  name     = google_cloud_run_v2_service.asla_app.name
  role     = "roles/run.invoker"
  member   = length(regexall("gserviceaccount\\.com$", data.google_client_openid_userinfo.me[0].email)) > 0 ? "serviceAccount:${data.google_client_openid_userinfo.me[0].email}" : "user:${data.google_client_openid_userinfo.me[0].email}"
}

resource "google_project_iam_member" "iap_caller_accessor" {
  count   = local.enable_iap ? 1 : 0
  project = local.gcp_project_id
  role    = "roles/iap.httpsResourceAccessor"
  member  = length(regexall("gserviceaccount\\.com$", data.google_client_openid_userinfo.me[0].email)) > 0 ? "serviceAccount:${data.google_client_openid_userinfo.me[0].email}" : "user:${data.google_client_openid_userinfo.me[0].email}"
}

resource "google_cloud_run_v2_service_iam_member" "iap_additional_invoker" {
  for_each = local.enable_iap ? toset(var.iap_members) : toset([])
  project  = google_cloud_run_v2_service.asla_app.project
  location = google_cloud_run_v2_service.asla_app.location
  name     = google_cloud_run_v2_service.asla_app.name
  role     = "roles/run.invoker"
  member   = each.key
}

resource "google_project_iam_member" "iap_additional_accessor" {
  for_each = local.enable_iap ? toset(var.iap_members) : toset([])
  project  = local.gcp_project_id
  role     = "roles/iap.httpsResourceAccessor"
  member   = each.key
}

# 8. Deploy-Time Batch Seeding Cloud Run Job (Decision 2B)
resource "google_cloud_run_v2_job" "asla_seed_job" {
  name                = "asla-seed-job"
  location            = var.gcp_region
  project             = local.gcp_project_id
  deletion_protection = false

  template {
    task_count = 1

    template {
      service_account = google_service_account.asla_app_sa.email
      max_retries     = 1
      timeout         = "600s"

      containers {
        image   = "${var.gcp_region}-docker.pkg.dev/${local.gcp_project_id}/${google_artifact_registry_repository.asla_repo.repository_id}/asla-web-app:latest"
        command = ["python3", "-m", "data.seed_entrypoint"]
        args    = []

        resources {
          limits = {
            cpu    = "1"
            memory = "1Gi"
          }
        }

        env {
          name  = "GCP_PROJECT_ID"
          value = local.gcp_project_id
        }
        env {
          name  = "GCP_REGION"
          value = var.gcp_region
        }
        env {
          name  = "SPANNER_INSTANCE_ID"
          value = google_spanner_instance.asla_instance.name
        }
        env {
          name  = "SPANNER_DATABASE_ID"
          value = google_spanner_database.thelook_sec_db.name
        }
        env {
          name  = "BIGQUERY_DATASET_ID"
          value = google_bigquery_dataset.security_logs.dataset_id
        }
        env {
          name  = "APP_BUILD_HASH"
          value = "${module.build_image.wait}-${sha256(jsonencode(local.app_build_triggers))}"
        }
      }
    }
  }

  depends_on = [
    module.build_image,
    google_spanner_database.thelook_sec_db,
    google_bigquery_table.app_security_events,
    google_bigquery_table.http_request_logs,
    google_bigquery_table.spanner_data_access_logs,
    google_project_iam_member.asla_app_sa_roles,
  ]
}

module "run_seed_job" {
  source  = "terraform-google-modules/gcloud/google"
  version = "~> 4.0"

  platform                 = "linux"
  skip_download            = false
  upgrade                  = false
  gcloud_sdk_version       = "500.0.0"
  service_account_key_file = var.service_account_key_file
  module_depends_on        = [google_cloud_run_v2_job.asla_seed_job]

  create_cmd_triggers   = merge(local.seed_run_triggers, { image_wait = module.build_image.wait })
  create_cmd_entrypoint = "chmod +x ${path.module}/scripts/run_seed_job.sh;${path.module}/scripts/run_seed_job.sh"
  create_cmd_body       = "${local.gcp_project_id} ${var.gcp_region} ${google_cloud_run_v2_job.asla_seed_job.name}"
}
