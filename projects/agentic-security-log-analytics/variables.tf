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

variable "gcp_project_id" {
  type        = string
  default     = ""
  description = "Qwiklabs mandatory variable: Target Google Cloud project ID."
}

variable "gcp_region" {
  type        = string
  default     = "us-central1"
  description = "Qwiklabs mandatory variable: Target Google Cloud region (us-central1, us-west1, us-west4, us-east1, us-east4)."
}

variable "gcp_zone" {
  type        = string
  default     = "us-central1-a"
  description = "Qwiklabs mandatory variable: Target Google Cloud zone."
}

variable "service_account_key_file" {
  type        = string
  default     = ""
  description = "Qwiklabs mandatory variable: Path to the runner service account key file."
}

variable "spanner_instance_id" {
  type        = string
  default     = "asla-spanner-instance"
  description = "Cloud Spanner Standard instance ID (100 processing units)."
}

variable "spanner_database_id" {
  type        = string
  default     = "thelook-sec-db"
  description = "Cloud Spanner database ID hosting the TheLook e-commerce tables and alert_incidents."
}

variable "bigquery_dataset_id" {
  type        = string
  default     = "asla_security_logs"
  description = "BigQuery dataset ID hosting the 30-day pre-generated security telemetry tables and unified view."
}

variable "live_logs_dataset_id" {
  type        = string
  default     = "asla_live_logs"
  description = "BigQuery linked dataset ID backed by the Cloud Logging Log Analytics bucket."
}

variable "data_agent_id" {
  type        = string
  default     = "asla-soc-analyst"
  description = "Prefix for the BigQuery Conversational Analytics Data Agent ID (suffixed with random hex to avoid 30-day soft-delete collisions)."
}

variable "argolis" {
  type        = bool
  default     = false
  description = "When true, enables Cloud Run built-in Identity-Aware Proxy (IAP) for internal Google Argolis environments where allUsers IAM bindings are restricted by organization policy."
}

variable "enable_iap" {
  type        = bool
  default     = false
  description = "When true (or when var.argolis is true), enables Cloud Run built-in Identity-Aware Proxy; when false (default for Qwiklabs and standalone deployments), grants roles/run.invoker to allUsers."
}

variable "iap_members" {
  type        = list(string)
  default     = []
  description = "Optional IAM members (e.g., user:alice@example.com, group:soc@example.com) granted Cloud Run invoker and IAP accessor roles when enable_iap is true, in addition to the Terraform caller."
}
