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

variable "project_id" {
  description = "The Google Cloud project ID to deploy resources into."
  type        = string
}

variable "region" {
  description = "The Google Cloud region for GKE and Compute Engine resources."
  type        = string
  default     = "us-central1"
}

variable "reservation_zone" {
  description = "The Google Cloud zone for the C4 instance reservation. Defaults to the first UP zone in var.region when null."
  type        = string
  default     = null
}

variable "resource_prefix" {
  description = "Prefix applied to all created Google Cloud resources."
  type        = string
  default     = "crossgen-demo"

  validation {
    condition     = can(regex("^[a-z]([a-z0-9-]{0,17}[a-z0-9])?$", var.resource_prefix))
    error_message = "resource_prefix must be 1 to 19 characters, start with a lowercase letter, end with a lowercase letter or digit, and contain only lowercase letters, digits, and hyphens."
  }
}

variable "enable_c4_reservation" {
  description = "Whether to provision a single C4 instance reservation to simulate capacity stockouts."
  type        = bool
  default     = true
}

variable "enable_rebalancer_wif" {
  description = "Whether to bind roles/compute.viewer directly to the Day-2 Rebalancer CronJob Workload Identity Federation principal."
  type        = bool
  default     = true
}

variable "rebalancer_namespace" {
  description = "Kubernetes namespace hosting the Day-2 Rebalancer CronJob ServiceAccount."
  type        = string
  default     = "default"

  validation {
    condition     = can(regex("^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$", var.rebalancer_namespace))
    error_message = "rebalancer_namespace must be a valid RFC 1123 DNS label (1 to 63 lowercase alphanumeric characters or hyphens, starting and ending with an alphanumeric character)."
  }
}

variable "rebalancer_ksa_name" {
  description = "Name of the Kubernetes ServiceAccount granted roles/compute.viewer through Workload Identity Federation."
  type        = string
  default     = "crossgen-stateful-rebalancer"

  validation {
    condition     = length(var.rebalancer_ksa_name) <= 253 && can(regex("^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$", var.rebalancer_ksa_name))
    error_message = "rebalancer_ksa_name must be a valid RFC 1123 DNS subdomain (1 to 253 lowercase alphanumeric characters, hyphens, or dots, with each label starting and ending with an alphanumeric character)."
  }
}
