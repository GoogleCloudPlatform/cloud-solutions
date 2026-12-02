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

output "cross_cloud" {
  description = "Values that both configurations must agree on. Save this object to temp/cross_cloud.json for the cross_cloud variable of the Google Cloud configuration. aws_vpn_tunnels is empty until you set ha_vpn_interface_ips, and then lists the four tunnels in order."
  value = {
    aws_vpc_cidr      = local.vpc_cidr
    aws_vm_private_ip = aws_instance.source.private_ip
    aws_bgp_asn       = var.aws_bgp_asn
    aws_vpn_tunnels   = local.vpn_tunnels
    cloud_router_asn  = var.cloud_router_asn
    lb_source_ranges  = local.lb_source_ranges
    app_port          = local.app_port
  }
}

output "instance_id" {
  description = "ID of the source EC2 instance."
  value       = aws_instance.source.id
}

output "volume_ids" {
  description = "IDs of the source boot and data volumes. The cleanup script deletes leftover snapshots of these volumes."
  value       = [aws_instance.source.root_block_device[0].volume_id, aws_ebs_volume.data.id]
}

output "discovery_user_name" {
  description = "IAM user with read-only permissions for Migration Center discovery."
  value       = aws_iam_user.migration["discovery"].name
}

output "m2vm_user_name" {
  description = "IAM user for the Migrate to Virtual Machines AWS source."
  value       = aws_iam_user.migration["m2vm"].name
}
