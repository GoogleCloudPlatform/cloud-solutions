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

output "project_id" {
  description = "Google Cloud project ID that hosts the testbed and whose regional quota the pre-flight checks evaluate."
  value       = var.project_id
}

output "region" {
  description = "Google Cloud region whose Hyperdisk Balanced quota the pre-flight checks evaluate."
  value       = google_compute_subnetwork.testbed.region
}

output "cluster_name" {
  description = "Name of the zonal GKE Standard testbed cluster."
  value       = google_container_cluster.testbed.name
}

output "cluster_location" {
  description = "Zone of the GKE Standard testbed cluster."
  value       = google_container_cluster.testbed.location
}

output "node_service_account_email" {
  description = "Least-privilege node service account to reference in ComputeClass nodePoolConfig.serviceAccount fields."
  value       = google_service_account.nodes.email
}

output "get_credentials_command" {
  description = "gcloud command that writes a kubeconfig entry for the DNS-based control plane endpoint of the testbed cluster."
  value       = "gcloud container clusters get-credentials ${google_container_cluster.testbed.name} --project=${var.project_id} --location=${google_container_cluster.testbed.location} --dns-endpoint"
}
