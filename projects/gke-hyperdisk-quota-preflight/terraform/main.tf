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

resource "google_project_service" "required_apis" {
  for_each = toset([
    "cloudquotas.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "compute.googleapis.com",
    "container.googleapis.com",
    "iam.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
  ])

  project                    = var.project_id
  service                    = each.key
  disable_dependent_services = false
  disable_on_destroy         = false
}

resource "random_id" "suffix" {
  byte_length = 2
}

locals {
  name_prefix  = "${var.resource_prefix}-${random_id.suffix.hex}"
  cluster_name = "${local.name_prefix}-gke"
  common_labels = {
    environment = "demo"
    workload    = "gke-hyperdisk-quota-preflight"
  }
}

resource "google_compute_network" "testbed" {
  name                    = "${local.name_prefix}-net"
  project                 = var.project_id
  auto_create_subnetworks = false

  depends_on = [google_project_service.required_apis]
}

resource "google_compute_subnetwork" "testbed" {
  name                     = "${local.name_prefix}-subnet"
  project                  = var.project_id
  region                   = var.region
  network                  = google_compute_network.testbed.id
  ip_cidr_range            = "10.40.0.0/24"
  private_ip_google_access = true

  # VPC Flow Logs record the traffic of any node that a ComputeClass
  # auto-creates. The testbed runs no nodes, so the logs stay empty and cost
  # nothing until nodes exist.
  log_config {
    aggregation_interval = "INTERVAL_5_SEC"
    flow_sampling        = 0.5
    metadata             = "INCLUDE_ALL_METADATA"
  }

  secondary_ip_range {
    range_name    = "pods"
    ip_cidr_range = "10.44.0.0/16"
  }

  secondary_ip_range {
    range_name    = "services"
    ip_cidr_range = "10.48.0.0/20"
  }
}

# Least-privilege identity that ComputeClass nodePoolConfig.serviceAccount
# fields can reference for auto-created node pools, instead of the Compute
# Engine default service account.
resource "google_service_account" "nodes" {
  account_id   = "${local.name_prefix}-nodes"
  display_name = "GKE Hyperdisk quota pre-flight testbed node service account"
  project      = var.project_id

  depends_on = [google_project_service.required_apis]
}

resource "google_project_iam_member" "nodes_default_role" {
  project = var.project_id
  role    = "roles/container.defaultNodeServiceAccount"
  member  = "serviceAccount:${google_service_account.nodes.email}"
}

# GKE versions that the release channel offers in the testbed zone.
data "google_container_engine_versions" "testbed" {
  project  = var.project_id
  location = var.zone

  depends_on = [google_project_service.required_apis]
}

locals {
  # GKE creates a cluster without a default node pool when the configuration
  # sets no initial_node_count, node_config, or node_pool, but only from this
  # version on. Earlier versions create a default node pool that runs nodes.
  nodeless_min_version = "1.36.4-gke.1469000"
  candidate_versions = {
    minimum = local.nodeless_min_version
    default = data.google_container_engine_versions.testbed.release_channel_default_version[var.release_channel]
    latest  = data.google_container_engine_versions.testbed.release_channel_latest_version[var.release_channel]
  }
  version_parts = {
    for name, version in local.candidate_versions : name => [
      for part in regex("^(\\d+)\\.(\\d+)\\.(\\d+)-gke\\.(\\d+)", version) : tonumber(part)
    ]
  }
  # Comparable number for each version, such as 1036004 * 10^8 + 2377000 for
  # 1.36.4-gke.2377000.
  version_keys = {
    for name, parts in local.version_parts : name => (
      ((parts[0] * 1000 + parts[1]) * 1000 + parts[2]) * 100000000 + parts[3]
    )
  }
  # Keep the channel default when it supports clusters without node pools.
  # Otherwise, start from the newest version of the channel.
  cluster_version = (
    local.version_keys["default"] >= local.version_keys["minimum"]
    ? null
    : local.candidate_versions["latest"]
  )
}

# Zonal GKE Standard cluster without node pools. The configuration sets no
# initial_node_count, node_config, or node_pool, so GKE creates no default node
# pool, the testbed runs no nodes, and it creates no Hyperdisk volumes. The
# pre-flight skill evaluates scale-out scenarios against this cluster and the
# live regional quota without provisioning the demand that the scenarios
# describe.
resource "google_container_cluster" "testbed" {
  name     = local.cluster_name
  project  = var.project_id
  location = var.zone

  network    = google_compute_network.testbed.id
  subnetwork = google_compute_subnetwork.testbed.id

  min_master_version = local.cluster_version
  resource_labels    = local.common_labels

  # The testbed is disposable, so terraform destroy must be able to delete the
  # cluster without a separate apply that turns deletion protection off.
  deletion_protection = false

  # GKE Dataplane V2 enforces Kubernetes NetworkPolicy objects without extra
  # cost. GKE can set the datapath provider only when it creates the cluster.
  datapath_provider = "ADVANCED_DATAPATH"

  # Shielded GKE nodes and disabled legacy ABAC are the provider defaults.
  # The configuration sets them explicitly so that a later edit cannot weaken
  # them unnoticed.
  enable_shielded_nodes = true
  enable_legacy_abac    = false

  # Kubernetes clients authenticate with IAM through gke-gcloud-auth-plugin,
  # so the cluster issues no static client certificate.
  master_auth {
    client_certificate_config {
      issue_client_certificate = false
    }
  }

  ip_allocation_policy {
    cluster_secondary_range_name  = "pods"
    services_secondary_range_name = "services"
  }

  # Nodes that a ComputeClass auto-creates get internal IP addresses only.
  private_cluster_config {
    enable_private_nodes = true
  }

  # Expose the control plane only through the DNS-based endpoint, which
  # authorizes every request with IAM, and turn off the internal and external
  # IP-based endpoints, so no control plane IP address accepts connections.
  # Operators run kubectl from any workstation with gcloud credentials, without
  # authorized networks, bastion hosts, or VPN connections.
  control_plane_endpoints_config {
    dns_endpoint_config {
      allow_external_traffic = true
    }

    ip_endpoints_config {
      enabled = false
    }
  }

  # Turn off the unauthenticated kubelet read-only port (10255) on node pools
  # that a ComputeClass auto-creates.
  node_pool_defaults {
    node_config_defaults {
      insecure_kubelet_readonly_port_enabled = "FALSE"
    }
  }

  release_channel {
    channel = var.release_channel
  }

  workload_identity_config {
    workload_pool = "${var.project_id}.svc.id.goog"
  }

  lifecycle {
    # The release channel upgrades the cluster after creation, so a newer
    # channel version must not cause a later update.
    ignore_changes = [min_master_version]

    precondition {
      condition     = startswith(var.zone, "${var.region}-")
      error_message = "zone must be a zone of var.region so that the cluster consumes the regional quota that the pre-flight checks evaluate."
    }

    precondition {
      condition     = local.version_keys["latest"] >= local.version_keys["minimum"]
      error_message = "The release channel offers no GKE version ${local.nodeless_min_version} or later in var.zone, which a cluster without node pools requires. Choose another release_channel."
    }
  }

  depends_on = [google_project_iam_member.nodes_default_role]
}
