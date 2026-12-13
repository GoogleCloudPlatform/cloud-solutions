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

locals {
  services = toset([
    "cloudresourcemanager.googleapis.com",
    "compute.googleapis.com",
    "container.googleapis.com",
  ])
  reservation_zone = var.reservation_zone != null ? var.reservation_zone : data.google_compute_zones.available[0].names[0]
}

resource "google_project_service" "required_apis" {
  for_each                   = local.services
  project                    = var.project_id
  service                    = each.key
  disable_on_destroy         = false
  disable_dependent_services = false
}

data "google_compute_zones" "available" {
  count      = var.reservation_zone == null ? 1 : 0
  project    = var.project_id
  region     = var.region
  status     = "UP"
  depends_on = [google_project_service.required_apis]
}

resource "random_id" "suffix" {
  byte_length = 2
}

resource "google_compute_network" "vpc" {
  name                    = "${var.resource_prefix}-vpc-${random_id.suffix.hex}"
  auto_create_subnetworks = false
  project                 = var.project_id
  depends_on              = [google_project_service.required_apis]
}

resource "google_compute_subnetwork" "subnet" {
  name                     = "${var.resource_prefix}-subnet-${random_id.suffix.hex}"
  ip_cidr_range            = "10.10.0.0/24"
  region                   = var.region
  network                  = google_compute_network.vpc.id
  project                  = var.project_id
  private_ip_google_access = true

  secondary_ip_range {
    range_name    = "gke-pods"
    ip_cidr_range = "10.48.0.0/14"
  }

  secondary_ip_range {
    range_name    = "gke-services"
    ip_cidr_range = "10.52.0.0/20"
  }
}

# Cloud Router and Cloud NAT provide outbound internet egress for private
# GKE Autopilot nodes (for example, pulling container images from Docker Hub).
resource "google_compute_router" "router" {
  name    = "${var.resource_prefix}-router-${random_id.suffix.hex}"
  region  = var.region
  network = google_compute_network.vpc.id
  project = var.project_id
}

resource "google_compute_router_nat" "nat" {
  name                               = "${var.resource_prefix}-nat-${random_id.suffix.hex}"
  router                             = google_compute_router.router.name
  region                             = var.region
  project                            = var.project_id
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"

  log_config {
    enable = false
    filter = "ERRORS_ONLY"
  }
}

resource "google_container_cluster" "autopilot_cluster" {
  name                = "${var.resource_prefix}-cluster-${random_id.suffix.hex}"
  location            = var.region
  project             = var.project_id
  enable_autopilot    = true
  deletion_protection = false

  network    = google_compute_network.vpc.name
  subnetwork = google_compute_subnetwork.subnet.name

  ip_allocation_policy {
    cluster_secondary_range_name  = "gke-pods"
    services_secondary_range_name = "gke-services"
  }

  private_cluster_config {
    enable_private_nodes = true
  }

  release_channel {
    channel = "REGULAR"
  }

  depends_on = [
    google_compute_router_nat.nat,
    google_project_service.required_apis,
  ]
}

# Single-instance C4 reservation to simulate a deterministic Gen4 capacity
# stockout when scaling beyond one replica; see ../README.md.
resource "google_compute_reservation" "c4_reservation" {
  count   = var.enable_c4_reservation ? 1 : 0
  name    = "${var.resource_prefix}-c4-res-${random_id.suffix.hex}"
  zone    = local.reservation_zone
  project = var.project_id

  specific_reservation {
    count = 1
    instance_properties {
      machine_type = "c4-standard-4"
    }
  }
  specific_reservation_required = false

  lifecycle {
    precondition {
      condition     = startswith(local.reservation_zone, "${var.region}-")
      error_message = "reservation_zone (${local.reservation_zone}) must belong to region (${var.region})."
    }
  }

  depends_on = [google_project_service.required_apis]
}

# Direct Workload Identity Federation (WIF) principal binding for the
# in-cluster Day-2 Rebalancer CronJob. For production or shared multi-cluster
# projects, deploy the rebalancer in a dedicated namespace (because WIF
# identity sameness spans clusters in a project) and replace
# roles/compute.viewer with a custom role scoped to compute.reservations.list,
# compute.advice.capacity, and compute.disks.get.
data "google_project" "current" {
  count      = var.enable_rebalancer_wif ? 1 : 0
  project_id = var.project_id
  depends_on = [google_project_service.required_apis]
}

resource "google_project_iam_member" "rebalancer_compute_viewer" {
  count      = var.enable_rebalancer_wif ? 1 : 0
  project    = var.project_id
  role       = "roles/compute.viewer"
  member     = "principal://iam.googleapis.com/projects/${data.google_project.current[0].number}/locations/global/workloadIdentityPools/${var.project_id}.svc.id.goog/subject/ns/${var.rebalancer_namespace}/sa/${var.rebalancer_ksa_name}"
  depends_on = [google_container_cluster.autopilot_cluster]
}
