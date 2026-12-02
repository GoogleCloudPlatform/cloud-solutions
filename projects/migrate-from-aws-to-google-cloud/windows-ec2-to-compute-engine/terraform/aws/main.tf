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

data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

# AWS-provided Windows Server 2025 AMIs boot with UEFI, so Compute Engine can run
# the migrated VM with Secure Boot.
data "aws_ami" "windows" {
  most_recent = true
  owners      = ["amazon"]

  filter {
    name   = "name"
    values = ["Windows_Server-2025-English-Full-Base-*"]
  }

  filter {
    name   = "architecture"
    values = ["x86_64"]
  }
}

data "aws_ec2_instance_type_offerings" "source" {
  location_type = "availability-zone"

  filter {
    name   = "instance-type"
    values = [var.instance_type]
  }
}

locals {
  vpc_cidr          = "10.20.0.0/16"
  subnet_cidr       = "10.20.1.0/24"
  vm_private_ip     = "10.20.1.10"
  lb_source_ranges  = ["35.191.0.0/16", "130.211.0.0/22"]
  app_port          = 80
  availability_zone = sort(data.aws_ec2_instance_type_offerings.source.locations)[0]
  partition         = data.aws_partition.current.partition
  ec2_arn_prefix    = "arn:${local.partition}:ec2:${var.aws_region}"
  instance_arns     = "${local.ec2_arn_prefix}:${data.aws_caller_identity.current.account_id}:instance/*"
  volume_arns       = "${local.ec2_arn_prefix}:${data.aws_caller_identity.current.account_id}:volume/*"
  snapshot_arns     = "${local.ec2_arn_prefix}::snapshot/*"

  # VPN connection i uses HA VPN interface i, and each connection has two
  # tunnels, so the four tunnels use HA VPN interfaces 0, 0, 1, and 1.
  vpn_tunnels = flatten([
    for index, connection in aws_vpn_connection.ha_vpn : [
      {
        outside_ip               = connection.tunnel1_address
        aws_inside_ip            = connection.tunnel1_vgw_inside_address
        cloud_router_inside_cidr = "${connection.tunnel1_cgw_inside_address}/30"
        ha_vpn_interface         = index
      },
      {
        outside_ip               = connection.tunnel2_address
        aws_inside_ip            = connection.tunnel2_vgw_inside_address
        cloud_router_inside_cidr = "${connection.tunnel2_cgw_inside_address}/30"
        ha_vpn_interface         = index
      },
    ]
  ])
}

# --- Source network ---

resource "aws_vpc" "source" {
  cidr_block           = local.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = {
    Name = "${var.prefix}-vpc"
  }
}

resource "aws_internet_gateway" "source" {
  vpc_id = aws_vpc.source.id

  tags = {
    Name = "${var.prefix}-igw"
  }
}

resource "aws_subnet" "source" {
  vpc_id            = aws_vpc.source.id
  cidr_block        = local.subnet_cidr
  availability_zone = local.availability_zone

  tags = {
    Name = "${var.prefix}-subnet"
  }
}

resource "aws_route_table" "source" {
  vpc_id = aws_vpc.source.id

  tags = {
    Name = "${var.prefix}-rt"
  }
}

resource "aws_route" "internet" {
  route_table_id         = aws_route_table.source.id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.source.id
}

resource "aws_route_table_association" "source" {
  subnet_id      = aws_subnet.source.id
  route_table_id = aws_route_table.source.id
}

resource "aws_security_group" "source" {
  name        = "${var.prefix}-sg"
  description = "Sample IIS site: HTTP from Google Cloud load balancer ranges only"
  vpc_id      = aws_vpc.source.id

  tags = {
    Name = "${var.prefix}-sg"
  }
}

resource "aws_vpc_security_group_ingress_rule" "lb" {
  for_each = toset(local.lb_source_ranges)

  security_group_id = aws_security_group.source.id
  description       = "Load balancer health checks and proxied traffic over the VPN"
  cidr_ipv4         = each.value
  ip_protocol       = "tcp"
  from_port         = local.app_port
  to_port           = local.app_port
}

# Terraform removes the default egress rule of a security group. Systems
# Manager and Windows Update need outbound HTTP and HTTPS. Windows activation
# against AWS uses link-local addresses that security groups don't filter.
resource "aws_vpc_security_group_egress_rule" "web" {
  for_each = toset(["80", "443"])

  security_group_id = aws_security_group.source.id
  description       = "Outbound access for Systems Manager and Windows Update"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = tonumber(each.value)
  to_port           = tonumber(each.value)
}

# --- Source instance and data volume ---

resource "aws_iam_role" "source" {
  name = "${var.prefix}-ssm-${var.aws_region}"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ec2.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.source.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "source" {
  name = aws_iam_role.source.name
  role = aws_iam_role.source.name
}

resource "aws_ebs_volume" "data" {
  availability_zone = local.availability_zone
  size              = var.data_volume_size_gb
  type              = "gp3"
  encrypted         = true

  tags = {
    Name = "${var.prefix}-data"
  }
}

resource "aws_instance" "source" {
  ami                    = data.aws_ami.windows.id
  instance_type          = var.instance_type
  subnet_id              = aws_subnet.source.id
  private_ip             = local.vm_private_ip
  vpc_security_group_ids = [aws_security_group.source.id]
  iam_instance_profile   = aws_iam_instance_profile.source.name

  # Provides outbound internet access for Systems Manager and Windows Update
  # without deploying a NAT gateway. Use a NAT gateway in production.
  associate_public_ip_address = true

  user_data = join("\n", [
    "<powershell>",
    templatefile("${path.module}/vm_setup.ps1", { data_volume_id = aws_ebs_volume.data.id }),
    "</powershell>",
  ])

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = var.root_volume_size_gb
    encrypted   = true
  }

  tags = {
    Name = "${var.prefix}-vm"
  }

  lifecycle {
    # Keep the source instance when AWS publishes a newer AMI or the setup
    # script changes.
    ignore_changes = [ami, user_data]
  }

  # Start first-boot setup only after the instance can reach the internet.
  depends_on = [
    aws_route.internet,
    aws_route_table_association.source,
    aws_vpc_security_group_egress_rule.web,
  ]
}

resource "aws_volume_attachment" "data" {
  device_name                    = "xvdf"
  volume_id                      = aws_ebs_volume.data.id
  instance_id                    = aws_instance.source.id
  stop_instance_before_detaching = true
}

# --- IAM users for Migration Center discovery and Migrate to Virtual Machines ---

# Read-only inventory, metrics, and operating system details for the EC2
# instance. Delete the access key after discovery.
data "aws_iam_policy_document" "discovery" {
  statement {
    sid = "ReadInventory"
    actions = [
      "cloudwatch:GetMetricData",
      "ec2:DescribeAddresses",
      "ec2:DescribeInstanceTypes",
      "ec2:DescribeInstances",
      "ec2:DescribeInternetGateways",
      "ec2:DescribeNatGateways",
      "ec2:DescribeNetworkAcls",
      "ec2:DescribeNetworkInterfaces",
      "ec2:DescribeRegions",
      "ec2:DescribeSubnets",
      "ec2:DescribeVolumes",
      "ec2:DescribeVpcs",
      "ssm:DescribeInstanceInformation",
    ]
    resources = ["*"]
  }
}

# The permissions that Migrate to Virtual Machines documents for AWS sources,
# with three restrictions: the user can snapshot and stop only instances tagged
# with this demo's prefix, and can tag only snapshots, so it can't tag another
# instance to pass those conditions. Like the documented policy, the user can
# tag any snapshot as a migration snapshot to read or delete it, so use a
# dedicated account.
data "aws_iam_policy_document" "m2vm" {
  statement {
    sid = "ReadInventory"
    actions = [
      "ec2:DescribeInstanceTypes",
      "ec2:DescribeInstances",
      "ec2:DescribeSnapshots",
      "ec2:DescribeVolumes",
    ]
    resources = ["*"]
  }

  # CreateSnapshots authorizes the instance, its volumes, and the new
  # snapshots separately, so only the instance ARN carries the tag condition.
  statement {
    sid       = "SnapshotDemoInstance"
    actions   = ["ec2:CreateSnapshots"]
    resources = [local.instance_arns]

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/demo"
      values   = [var.prefix]
    }
  }

  statement {
    sid       = "SnapshotVolumes"
    actions   = ["ec2:CreateSnapshots"]
    resources = [local.volume_arns, local.snapshot_arns]
  }

  statement {
    sid       = "TagSnapshots"
    actions   = ["ec2:CreateTags"]
    resources = [local.snapshot_arns]
  }

  statement {
    sid       = "StopDemoInstance"
    actions   = ["ec2:StopInstances"]
    resources = [local.instance_arns]

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/demo"
      values   = [var.prefix]
    }
  }

  statement {
    sid = "ReadAndDeleteMigrationSnapshots"
    actions = [
      "ebs:GetSnapshotBlock",
      "ebs:ListChangedBlocks",
      "ebs:ListSnapshotBlocks",
      "ec2:DeleteSnapshot",
      "ec2:DeleteTags",
    ]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/m2vm-resource"
      values   = ["snapshot"]
    }
  }
}

# Both services authenticate with IAM user access keys, which you create with
# the AWS CLI so the secret access keys stay out of Terraform state.
resource "aws_iam_user" "migration" {
  for_each = toset(["discovery", "m2vm"])

  name          = "${var.prefix}-${each.key}-${var.aws_region}"
  force_destroy = true
}

resource "aws_iam_user_policy" "migration" {
  for_each = {
    discovery = data.aws_iam_policy_document.discovery.json
    m2vm      = data.aws_iam_policy_document.m2vm.json
  }

  name   = "${var.prefix}-${each.key}"
  user   = aws_iam_user.migration[each.key].name
  policy = each.value
}

# --- Virtual private gateway and Site-to-Site VPN connections ---

resource "aws_vpn_gateway" "source" {
  vpc_id          = aws_vpc.source.id
  amazon_side_asn = tostring(var.aws_bgp_asn)

  tags = {
    Name = "${var.prefix}-vgw"
  }
}

# Adds the Google Cloud prefixes that Cloud Router advertises over BGP to the
# subnet's route table.
resource "aws_vpn_gateway_route_propagation" "source" {
  vpn_gateway_id = aws_vpn_gateway.source.id
  route_table_id = aws_route_table.source.id
}

resource "aws_customer_gateway" "ha_vpn" {
  count = var.ha_vpn_interface_ips != null ? 2 : 0

  bgp_asn    = tostring(var.cloud_router_asn)
  ip_address = var.ha_vpn_interface_ips[count.index]
  type       = "ipsec.1"

  tags = {
    Name = "${var.prefix}-ha-vpn-${count.index}"
  }
}

# Each tunnel offers a single IKEv2 proposal that Cloud VPN supports, which
# keeps IKE messages small enough to avoid fragmentation.
resource "aws_vpn_connection" "ha_vpn" {
  count = var.ha_vpn_interface_ips != null ? 2 : 0

  vpn_gateway_id      = aws_vpn_gateway.source.id
  customer_gateway_id = aws_customer_gateway.ha_vpn[count.index].id
  type                = "ipsec.1"
  static_routes_only  = false

  tunnel1_inside_cidr                  = var.vpn_inside_cidrs[2 * count.index]
  tunnel1_preshared_key                = var.vpn_shared_key
  tunnel1_ike_versions                 = ["ikev2"]
  tunnel1_phase1_encryption_algorithms = ["AES256"]
  tunnel1_phase1_integrity_algorithms  = ["SHA2-256"]
  tunnel1_phase1_dh_group_numbers      = [14]
  tunnel1_phase2_encryption_algorithms = ["AES256"]
  tunnel1_phase2_integrity_algorithms  = ["SHA2-256"]
  tunnel1_phase2_dh_group_numbers      = [14]

  tunnel2_inside_cidr                  = var.vpn_inside_cidrs[2 * count.index + 1]
  tunnel2_preshared_key                = var.vpn_shared_key
  tunnel2_ike_versions                 = ["ikev2"]
  tunnel2_phase1_encryption_algorithms = ["AES256"]
  tunnel2_phase1_integrity_algorithms  = ["SHA2-256"]
  tunnel2_phase1_dh_group_numbers      = [14]
  tunnel2_phase2_encryption_algorithms = ["AES256"]
  tunnel2_phase2_integrity_algorithms  = ["SHA2-256"]
  tunnel2_phase2_dh_group_numbers      = [14]

  tags = {
    Name = "${var.prefix}-vpn-${count.index}"
  }
}
