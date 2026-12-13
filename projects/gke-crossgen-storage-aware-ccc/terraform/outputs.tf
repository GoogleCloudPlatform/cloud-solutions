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

output "cluster_name" {
  description = "The name of the provisioned GKE Autopilot cluster."
  value       = google_container_cluster.autopilot_cluster.name
}

output "cluster_location" {
  description = "The Google Cloud region of the GKE Autopilot cluster."
  value       = google_container_cluster.autopilot_cluster.location
}

output "get_credentials_command" {
  description = "The gcloud command to authenticate kubectl with the GKE cluster."
  value       = "gcloud container clusters get-credentials ${google_container_cluster.autopilot_cluster.name} --region ${google_container_cluster.autopilot_cluster.location} --project ${var.project_id}"
}

output "c4_reservation_name" {
  description = "The name of the C4 instance reservation used to simulate capacity constraints."
  value       = length(google_compute_reservation.c4_reservation) > 0 ? google_compute_reservation.c4_reservation[0].name : "none"
}

output "reservation_zone" {
  description = "The Google Cloud zone hosting the C4 instance reservation."
  value       = local.reservation_zone
}

output "rebalancer_wif_principal" {
  description = "The Workload Identity Federation principal bound to roles/compute.viewer for the Day-2 Rebalancer CronJob."
  value       = length(google_project_iam_member.rebalancer_compute_viewer) > 0 ? google_project_iam_member.rebalancer_compute_viewer[0].member : "none"
}
