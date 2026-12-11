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

output "shopping_mall_url" {
  description = "Cloud Run URL (/shop) for UI 1: TheLook E-Commerce Storefront."
  value       = "${google_cloud_run_v2_service.asla_app.uri}/shop"
}

output "attack_simulator_url" {
  description = "Cloud Run URL (/simulator) for UI 2: Red Team Attack Simulator & Telemetry Console."
  value       = "${google_cloud_run_v2_service.asla_app.uri}/simulator"
}

output "bigquery_dataset_id" {
  description = "BigQuery dataset ID hosting the 30-day pre-generated security logs and unified view."
  value       = google_bigquery_dataset.security_logs.dataset_id
}

output "live_logs_dataset_id" {
  description = "BigQuery linked dataset ID backed by the Cloud Logging Log Analytics bucket."
  value       = google_logging_linked_dataset.asla_live_logs.link_id
}

output "data_agent_id" {
  description = "Provisioned BigQuery Conversational Analytics Data Agent ID."
  value       = google_gemini_data_analytics_data_agent.soc_analyst.data_agent_id
}

output "spanner_instance_id" {
  description = "Provisioned Cloud Spanner instance ID."
  value       = google_spanner_instance.asla_instance.name
}

output "spanner_database_id" {
  description = "Provisioned Cloud Spanner database ID (thelook-sec-db)."
  value       = google_spanner_database.thelook_sec_db.name
}

output "alert_notification_channel_name" {
  description = "Cloud Monitoring Pub/Sub notification channel display name for Scenario 2."
  value       = google_monitoring_notification_channel.simulator_alerts_pubsub.display_name
}

output "gcp_project_id" {
  description = "Active Google Cloud project ID."
  value       = local.gcp_project_id
}

output "gcp_region" {
  description = "Active deployment region."
  value       = var.gcp_region
}
