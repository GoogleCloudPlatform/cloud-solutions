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

variable "project_id" {
  description = "Google Cloud project ID that hosts the GKE Hyperdisk quota pre-flight testbed."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "project_id must be a valid Google Cloud project ID between 6 and 30 characters."
  }
}

variable "region" {
  description = "Google Cloud region whose Hyperdisk Balanced quota the pre-flight checks evaluate. Terraform creates the subnetwork in this region."
  type        = string
  default     = "us-central1"

  validation {
    condition     = can(regex("^[a-z]+-[a-z]+[0-9]+$", var.region))
    error_message = "region must be a Google Cloud region name, such as us-central1."
  }
}

variable "zone" {
  description = "Google Cloud zone for the zonal GKE Standard cluster. The zone must belong to var.region."
  type        = string
  default     = "us-central1-a"

  validation {
    condition     = can(regex("^[a-z]+-[a-z]+[0-9]+-[a-z]$", var.zone))
    error_message = "zone must be a Google Cloud zone name, such as us-central1-a."
  }
}

variable "resource_prefix" {
  description = "Short lowercase prefix that Terraform prepends to testbed resource names."
  type        = string
  default     = "hd-preflight"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,14}[a-z0-9]$", var.resource_prefix))
    error_message = "resource_prefix must be 3 to 16 characters of lowercase letters, digits, and hyphens."
  }
}

variable "release_channel" {
  description = "GKE release channel for the testbed cluster. The channel must offer GKE 1.36.4-gke.1469000 or later in var.zone, which a cluster without node pools requires."
  type        = string
  default     = "REGULAR"

  validation {
    condition     = contains(["RAPID", "REGULAR", "STABLE", "EXTENDED"], var.release_channel)
    error_message = "release_channel must be one of RAPID, REGULAR, STABLE, or EXTENDED."
  }
}
