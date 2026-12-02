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

variable "aws_region" {
  description = "AWS region for the source environment."
  type        = string
}

variable "prefix" {
  description = "Resource name prefix: 3 to 12 lowercase letters, digits, or hyphens, starting with a letter. Keep the default (vm-demo) when following README.md and scripts/cleanup.sh."
  type        = string
  default     = "vm-demo"
  nullable    = false

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,11}$", var.prefix))
    error_message = "Use 3-12 lowercase letters, digits, or hyphens, starting with a letter."
  }
}

variable "instance_type" {
  description = "EC2 instance type for the source instance. Windows Server 2025 AMIs boot with UEFI, so use a Nitro-based type."
  type        = string
  default     = "m6i.large"
}

variable "root_volume_size_gb" {
  description = "Size in GiB of the C: boot volume."
  type        = number
  default     = 50
}

variable "data_volume_size_gb" {
  description = "Size in GiB of the D: data volume."
  type        = number
  default     = 16
}

# AWS Site-to-Site VPN connections require the IPsec pre-shared key in resource
# configuration, so Terraform persists it in state. Use an encrypted remote
# backend outside ephemeral demos.
variable "vpn_shared_key" {
  description = "Pre-shared key for all four VPN tunnels."
  type        = string
  sensitive   = true
  nullable    = false

  validation {
    condition     = can(regex("^[A-Za-z1-9._][A-Za-z0-9._]{7,63}$", var.vpn_shared_key))
    error_message = "Use 8-64 letters, digits, periods, or underscores, not starting with 0, as AWS requires."
  }
}

variable "ha_vpn_interface_ips" {
  description = "Google Cloud HA VPN interface IPs. Set this after you deploy the Google Cloud foundation."
  type        = list(string)
  default     = null

  validation {
    condition     = var.ha_vpn_interface_ips == null || length(var.ha_vpn_interface_ips) == 2
    error_message = "Provide both HA VPN interface IPs from the ha_vpn_interface_ips output of terraform/gcp."
  }
}

variable "aws_bgp_asn" {
  description = "Private BGP ASN of the AWS virtual private gateway."
  type        = number
  default     = 64515
}

variable "cloud_router_asn" {
  description = "Private BGP ASN of Cloud Router."
  type        = number
  default     = 64514
}

variable "vpn_inside_cidrs" {
  description = "Inside /30 CIDR ranges for the four tunnels, in tunnel order. AWS takes the first host address of each range and Cloud Router takes the second."
  type        = list(string)
  default     = ["169.254.21.0/30", "169.254.22.0/30", "169.254.23.0/30", "169.254.24.0/30"]

  validation {
    condition = length(var.vpn_inside_cidrs) == 4 && length(distinct(var.vpn_inside_cidrs)) == 4 && alltrue([
      for cidr in var.vpn_inside_cidrs : try(
        startswith(cidr, "169.254.") && endswith(cidr, "/30") && cidrhost(cidr, 0) == split("/", cidr)[0],
        false,
      ) && !contains(["169.254.0.0/30", "169.254.1.0/30", "169.254.2.0/30", "169.254.3.0/30", "169.254.4.0/30", "169.254.5.0/30", "169.254.169.252/30"], cidr)
    ])
    error_message = "Provide four distinct, aligned /30 ranges from 169.254.0.0/16 that AWS doesn't reserve (169.254.0.0/30 through 169.254.5.0/30, and 169.254.169.252/30)."
  }
}
