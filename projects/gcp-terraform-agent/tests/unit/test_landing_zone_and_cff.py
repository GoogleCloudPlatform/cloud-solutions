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

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.tools.cff_catalog import CFF_REF, validate_cff_module_sources
from app.tools.landing_zone import parse_terraform_network_ast
from app.tools.terraform_validator import (
    validate_terraform_workspace,
    write_terraform_file,
)


def test_parse_terraform_network_ast_extracts_cff_and_resource_vpcs(tmp_path: Path) -> None:
    tf = tmp_path / "net.tf"
    tf.write_text(
        """
module "vpc" {
  source     = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/net-vpc?ref=v60.0.0"
  project_id = var.project_id
  name       = "shared-vpc-prod"
  subnets = [
    {
      name          = "apps-subnet"
      region        = "us-central1"
      ip_cidr_range = "10.10.0.0/24"
    }
  ]
}
""",
        encoding="utf-8",
    )
    nets = parse_terraform_network_ast(tmp_path)
    assert len(nets) == 1
    assert nets[0]["vpc_name"] == "shared-vpc-prod"
    assert nets[0]["subnets"] == ["apps-subnet"]


def test_cff_source_validator_rejects_obsolete_v30_and_404_gke_cluster() -> None:
    bad = {
        "gke.tf": """
module "gke" {
  source  = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/gke-cluster?ref=v30.0.0"
  version = "30.0.0"
  name    = "bad-gke"
}
"""
    }
    errors = validate_cff_module_sources(bad)
    assert any("unknown or deprecated CFF module 'gke-cluster'" in e for e in errors)
    assert any("remove 'version' attribute" in e for e in errors)


def test_real_terraform_compiler_validates_cff_v60_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORKSPACES_ROOT", str(tmp_path / "workspaces"))
    sid = "compiler-test"

    write_terraform_file(
        "variables.tf",
        """
variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "us-central1"
}
""",
        session_id=sid,
    )
    write_terraform_file(
        "network.tf",
        f"""
module "vpc" {{
  source     = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/net-vpc?ref={CFF_REF}"
  project_id = var.project_id
  name       = "app-vpc"
  subnets = [
    {{
      name          = "apps-subnet"
      region        = var.region
      ip_cidr_range = "10.20.0.0/24"
    }}
  ]
}}
""",
        session_id=sid,
    )
    write_terraform_file(
        "gke.tf",
        f"""
module "gke_cluster" {{
  source              = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/gke-cluster-standard?ref={CFF_REF}"
  project_id          = var.project_id
  name                = "app-gke"
  location            = var.region
  deletion_protection = false
  vpc_config = {{
    network    = module.vpc.self_link
    subnetwork = module.vpc.subnet_self_links["${{var.region}}/apps-subnet"]
  }}
}}
""",
        session_id=sid,
    )
    write_terraform_file(
        "storage.tf",
        f"""
module "assets_bucket" {{
  source     = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/gcs?ref={CFF_REF}"
  project_id = var.project_id
  name       = "app-assets-example"
  location   = var.region
}}
""",
        session_id=sid,
    )

    result = json.loads(
        validate_terraform_workspace(session_id=sid, run_terraform_init=bool(shutil.which("terraform")))
    )
    assert result["valid"] is True, result
    assert result["fmt_ok"] is True


def test_deployment_terraform_single_project_validates() -> None:
    tf_bin = shutil.which("terraform")
    if not tf_bin:
        pytest.skip("terraform binary unavailable")
    deploy_dir = (
        Path(__file__).resolve().parents[2]
        / "deployment"
        / "terraform"
        / "single-project"
    )
    init_proc = subprocess.run(
        [tf_bin, "init", "-backend=false", "-input=false", "-no-color"],
        cwd=str(deploy_dir),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert init_proc.returncode == 0, init_proc.stderr or init_proc.stdout
    val_proc = subprocess.run(
        [tf_bin, "validate", "-no-color"],
        cwd=str(deploy_dir),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert val_proc.returncode == 0, val_proc.stderr or val_proc.stdout
