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
  prod_subnet_name      = "${var.prefix}-prod"
  test_subnet_name      = "${var.prefix}-test"
  test_clone_tag        = "test-clone"
  lb_address_name       = "${var.prefix}-lb-ip"
  aws_vpn_tunnels       = var.cross_cloud.aws_vpn_tunnels
  enable_tunnels_and_lb = var.ssl_certificate_name != null
  backend_weights       = { aws = 100 - var.gce_weight, gce = var.gce_weight }

  # Add the VPN peer policy exception before creating the tunnels, because the
  # exception can take several minutes to take effect.
  enable_vpn_peer_exception = var.vpn_peer_policy_enforced && length(local.aws_vpn_tunnels) == 4
}

# --- Project APIs, organization policy exception, and foundation ---

module "project" {
  source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/project?ref=v59.2.0&depth=1"

  name          = var.project_id
  project_reuse = {}
  services = [
    "cloudquotas.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "compute.googleapis.com",
    "iam.googleapis.com",
    "iap.googleapis.com",
    "logging.googleapis.com",
    "migrationcenter.googleapis.com",
    "monitoring.googleapis.com",
    "networkconnectivity.googleapis.com",
    "orgpolicy.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "servicecontrol.googleapis.com",
    "servicemanagement.googleapis.com",
    "vmmigration.googleapis.com",
  ]
  org_policies = local.enable_vpn_peer_exception ? {
    "compute.restrictVpnPeerIPs" = {
      rules = [{ allow = { values = [for tunnel in local.aws_vpn_tunnels : tunnel.outside_ip] } }]
    }
  } : {}
  # Leave pre-existing Google-managed service agent bindings untouched on
  # destroy. The Migrate to Virtual Machines service agent role is granted
  # below, after the new service agent has time to propagate.
  service_agents_config = {
    skip_iam = ["compute-system", "migcenter", "vmmigration"]
  }
}

module "vpc" {
  source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/net-vpc?ref=v59.2.0&depth=1"

  project_id   = module.project.project_id
  name         = "${var.prefix}-vpc"
  routing_mode = "GLOBAL"
  # Private Google Access lets VMs without external IP addresses activate
  # Windows against kms.windows.googlecloud.com.
  subnets = [
    {
      name                  = local.prod_subnet_name
      region                = var.region
      ip_cidr_range         = var.prod_subnet_cidr
      description           = "Subnet for the migrated VM."
      enable_private_access = true
    },
    {
      name                  = local.test_subnet_name
      region                = var.region
      ip_cidr_range         = var.test_subnet_cidr
      description           = "Isolated subnet for test clones."
      enable_private_access = true
    },
  ]
}

module "firewall" {
  source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/net-vpc-firewall?ref=v59.2.0&depth=1"

  project_id = module.project.project_id
  network    = module.vpc.name
  default_rules_config = {
    disabled = true
  }
  ingress_rules = {
    "${var.prefix}-allow-iap" = {
      description   = "Allow RDP and HTTP only through IAP TCP forwarding."
      source_ranges = ["35.235.240.0/20"]
      targets       = [var.network_tag]
      rules         = [{ protocol = "tcp", ports = [3389, var.cross_cloud.app_port] }]
    }
    "${var.prefix}-allow-lb" = {
      description   = "Allow load balancer health checks and proxied traffic."
      source_ranges = var.cross_cloud.lb_source_ranges
      targets       = [var.network_tag]
      rules         = [{ protocol = "tcp", ports = [var.cross_cloud.app_port] }]
    }
  }
  egress_rules = {
    "${var.prefix}-deny-test-clone-to-aws" = {
      description        = "Deny traffic from test clones to the AWS VPC."
      deny               = true
      destination_ranges = [var.cross_cloud.aws_vpc_cidr]
      targets            = [local.test_clone_tag]
      rules              = [{ protocol = "all" }]
    }
  }
}

# Windows Update needs internet access. Test clones get no NAT, so they stay
# isolated from the internet.
module "nat" {
  source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/net-cloudnat?ref=v59.2.0&depth=1"

  project_id     = module.project.project_id
  region         = var.region
  name           = "${var.prefix}-nat"
  router_network = module.vpc.name
  logging_filter = "ERRORS_ONLY"
  config_source_subnetworks = {
    all = false
    subnetworks = [{
      self_link = module.vpc.subnet_self_links["${var.region}/${local.prod_subnet_name}"]
    }]
  }
}

module "vm_service_account" {
  source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/iam-service-account?ref=v59.2.0&depth=1"

  project_id   = module.project.project_id
  name         = "${var.prefix}-vm"
  display_name = "Migrated VM"
  iam_project_roles = {
    (var.project_id) = [
      "roles/logging.logWriter",
      "roles/monitoring.metricWriter",
    ]
  }
}

# On a new project, granting a role to the Migrate to Virtual Machines service
# agent right after the API is enabled can fail with "Service account ... does
# not exist", so wait before granting it.
resource "time_sleep" "m2vm_service_agent" {
  create_duration = "60s"
  depends_on      = [module.project]
}

resource "google_project_iam_member" "m2vm_service_agent_role" {
  project    = module.project.project_id
  role       = "roles/vmmigration.serviceAgent"
  member     = module.project.service_agents["vmmigration"].iam_email
  depends_on = [time_sleep.m2vm_service_agent]
}

# Keeps the existing role binding when you apply this configuration to a
# project that the project module previously granted the role in.
moved {
  from = module.project.google_project_iam_member.service_agents["vmmigration"]
  to   = google_project_iam_member.m2vm_service_agent_role
}

resource "google_service_account_iam_member" "m2vm_service_agent" {
  service_account_id = module.vm_service_account.id
  role               = "roles/iam.serviceAccountUser"
  member             = module.project.service_agents["vmmigration"].iam_email
  depends_on         = [time_sleep.m2vm_service_agent]
}

resource "google_service_account_iam_member" "operator" {
  service_account_id = module.vm_service_account.id
  role               = "roles/iam.serviceAccountUser"
  member             = var.operator_member
}

# --- Migration Center direct AWS discovery ---

# Migration Center runs the discovery as a Cloud Run job with this service
# account.
module "discovery_service_account" {
  source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/iam-service-account?ref=v59.2.0&depth=1"

  project_id   = module.project.project_id
  name         = "${var.prefix}-discovery"
  display_name = "Migration Center AWS discovery"
  iam_project_roles = {
    (var.project_id) = ["roles/migrationcenter.admin"]
  }
}

resource "google_service_account_iam_member" "discovery_operator" {
  service_account_id = module.discovery_service_account.id
  role               = "roles/iam.serviceAccountUser"
  member             = var.operator_member
}

# Holds the discovery user's AWS secret access key. You add the key as a secret
# version from the command line, so it stays out of Terraform state.
resource "google_secret_manager_secret" "aws_discovery" {
  project   = module.project.project_id
  secret_id = "${var.prefix}-aws-discovery"

  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_iam_member" "aws_discovery" {
  project   = module.project.project_id
  secret_id = google_secret_manager_secret.aws_discovery.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = module.discovery_service_account.iam_email
}

# --- HA VPN, Cloud Router BGP, and Network Connectivity Center ---

module "vpn" {
  source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/net-vpn-ha?ref=v59.2.0&depth=1"

  project_id = module.project.project_id
  region     = var.region
  network    = module.vpc.self_link
  name       = "${var.prefix}-vpn"
  router_config = {
    name = "${var.prefix}-router"
    asn  = var.cross_cloud.cloud_router_asn
    custom_advertise = {
      all_subnets = false
      ip_ranges = merge(
        { (var.prod_subnet_cidr) = "Prod subnet" },
        { for cidr in var.cross_cloud.lb_source_ranges : cidr => "Load balancer and health checks" },
      )
    }
  }
  peer_gateways = local.enable_tunnels_and_lb ? {
    aws = {
      external = {
        name            = "${var.prefix}-aws-gw"
        description     = "Outside IP addresses of the two AWS Site-to-Site VPN connections."
        redundancy_type = "FOUR_IPS_REDUNDANCY"
        interfaces      = [for tunnel in local.aws_vpn_tunnels : tunnel.outside_ip]
      }
    }
  } : {}
  tunnels = local.enable_tunnels_and_lb ? {
    for index, tunnel in local.aws_vpn_tunnels : tostring(index) => {
      name                            = "${var.prefix}-tunnel-${index}"
      peer_gateway                    = "aws"
      peer_external_gateway_interface = index
      vpn_gateway_interface           = tunnel.ha_vpn_interface
      peer_router_interface_name      = "${var.prefix}-if-${index}"
      bgp_session_range               = tunnel.cloud_router_inside_cidr
      shared_secret                   = var.vpn_shared_key
      bgp_peer = {
        name    = "${var.prefix}-bgp-${index}"
        address = tunnel.aws_inside_ip
        asn     = var.cross_cloud.aws_bgp_asn
      }
    }
  } : {}
}

resource "google_network_connectivity_hub" "hub" {
  count = local.enable_tunnels_and_lb ? 1 : 0

  project     = module.project.project_id
  name        = "${var.prefix}-hub"
  description = "Hub for the connection to AWS."
}

resource "google_network_connectivity_spoke" "vpn" {
  count = local.enable_tunnels_and_lb ? 1 : 0

  project     = module.project.project_id
  name        = "${var.prefix}-vpn-spoke"
  location    = var.region
  hub         = google_network_connectivity_hub.hub[0].id
  description = "All four HA VPN tunnels to AWS."

  linked_vpn_tunnels {
    uris                       = values(module.vpn.tunnel_self_links)
    site_to_site_data_transfer = false
  }
}

# --- Global external Application Load Balancer, Google Cloud Armor, and weighted backends ---

module "lb_address" {
  source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/net-address?ref=v59.2.0&depth=1"

  project_id = module.project.project_id
  global_addresses = {
    lb = {
      name        = local.lb_address_name
      description = "Load balancer static IP."
    }
  }
}

module "cloud_armor" {
  source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/net-cloud-armor?ref=v59.2.0&depth=1"
  count  = local.enable_tunnels_and_lb ? 1 : 0

  project_id = module.project.project_id
  name       = "${var.prefix}-policy"
  rules = {
    for index, attack in ["sqli", "xss"] : attack => {
      priority = 1000 + index
      action   = "deny(403)"
      match = {
        expression = "evaluatePreconfiguredWaf('${attack}-v422-stable', {'sensitivity': 1})"
      }
    }
  }
}

module "load_balancer" {
  source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/net-lb-app-ext?ref=v59.2.0&depth=1"
  count  = local.enable_tunnels_and_lb ? 1 : 0

  project_id          = module.project.project_id
  name                = "${var.prefix}-lb"
  use_classic_version = false
  protocol            = "HTTPS"
  forwarding_rules_config = {
    "" = {
      address = module.lb_address.global_addresses[local.lb_address_name].address
    }
  }
  ssl_certificates = {
    certificate_ids = [
      "projects/${module.project.project_id}/global/sslCertificates/${var.ssl_certificate_name}",
    ]
  }
  neg_configs = {
    aws = {
      hybrid = {
        network = module.vpc.self_link
        zone    = var.zone
        endpoints = {
          vm = {
            ip_address = var.cross_cloud.aws_vm_private_ip
            port       = var.cross_cloud.app_port
          }
        }
      }
    }
  }
  group_configs = {
    gce = {
      zone = var.zone
      instances = var.migrated_instance_name == "" ? [] : [
        "https://www.googleapis.com/compute/v1/projects/${module.project.project_id}/zones/${var.zone}/instances/${var.migrated_instance_name}",
      ]
      named_ports = { http = var.cross_cloud.app_port }
    }
  }
  backend_service_configs = {
    aws = {
      backends = [{
        group          = "aws"
        balancing_mode = "RATE"
        max_rate       = { per_endpoint = 100 }
      }]
      protocol        = "HTTP"
      security_policy = module.cloud_armor[0].id
    }
    gce = {
      backends        = [{ group = "gce" }]
      port_name       = "http"
      protocol        = "HTTP"
      security_policy = module.cloud_armor[0].id
    }
  }
  health_check_configs = {
    default = {
      check_interval_sec = 5
      healthy_threshold  = 2
      http = {
        port_specification = "USE_FIXED_PORT"
        port               = var.cross_cloud.app_port
        request_path       = var.health_check_path
      }
    }
  }
  urlmap_config = {
    default_route_action = {
      weighted_backend_services = {
        for backend, weight in local.backend_weights : backend => {
          weight        = weight
          header_action = { response_add = { "X-Served-By" = { value = backend } } }
        }
      }
    }
  }
}
