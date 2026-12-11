"""Landing zone inspection via HTTPS Git HCL AST and scoped gcloud."""

import glob
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import hcl2
from lark.exceptions import LarkError

_PROJECT_ID_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")


def validate_public_https_git_url(repo_url: str) -> str:
    """Enforces HTTPS-only public Git URLs and blocks private targets."""
    cleaned = repo_url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme != "https":
        raise ValueError(
            "Only HTTPS Git URLs are permitted "
            "(e.g. https://github.com/org/repo.git)."
        )
    if not parsed.netloc or parsed.username or parsed.password:
        raise ValueError(
            "Git URL must not embed credentials and must specify a valid host."
        )
    if "::" in cleaned or cleaned.startswith("-"):
        raise ValueError("Invalid Git repository URL syntax.")

    host = parsed.hostname or ""
    if host.lower() in {"localhost", "metadata.google.internal"}:
        raise ValueError("Access to local or metadata hostnames is blocked.")

    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_reserved
                or ip.is_multicast
            ):
                raise ValueError(
                    f"Target host '{host}' resolves to restricted "
                    f"non-public IP '{ip}'."
                )
    except socket.gaierror as err:
        raise ValueError(f"Unable to resolve Git host '{host}': {err}") from err

    return cleaned


def parse_terraform_network_ast(repo_dir: Path) -> list[dict[str, Any]]:
    """Extracts VPC, subnet, Shared VPC, and PSA from HCL files."""
    networks: list[dict[str, Any]] = []
    pattern = os.path.join(repo_dir, "**", "*.tf")
    for filepath_str in sorted(glob.glob(pattern, recursive=True)):
        filepath = Path(filepath_str)
        try:
            parsed = hcl2.loads(filepath.read_text(encoding="utf-8"))
        except (LarkError, OSError, UnicodeDecodeError, ValueError):
            continue

        rel_path = str(filepath.relative_to(repo_dir))
        for res_block in parsed.get("resource", []):
            if "google_compute_network" in res_block:
                for res_name, attrs in res_block[
                    "google_compute_network"
                ].items():
                    if isinstance(attrs, dict):
                        networks.append(
                            {
                                "declaration_type": "google_compute_network",
                                "block_name": res_name,
                                "vpc_name": attrs.get("name", res_name),
                                "project_id": attrs.get("project"),
                                "file": rel_path,
                            }
                        )
            if "google_compute_subnetwork" in res_block:
                for sub_name, attrs in res_block[
                    "google_compute_subnetwork"
                ].items():
                    if isinstance(attrs, dict):
                        networks.append(
                            {
                                "declaration_type": "google_compute_subnetwork",
                                "block_name": sub_name,
                                "subnet_name": attrs.get("name", sub_name),
                                "region": attrs.get("region"),
                                "ip_cidr_range": attrs.get("ip_cidr_range"),
                                "network": attrs.get("network"),
                                "file": rel_path,
                            }
                        )

        for mod_block in parsed.get("module", []):
            for mod_name, attrs in mod_block.items():
                if not isinstance(attrs, dict):
                    continue
                src = str(attrs.get("source", ""))
                if (
                    "net-vpc" in src
                    or "terraform-google-modules/network" in src
                ):
                    subnets_raw = attrs.get("subnets") or []
                    subnet_names = [
                        s.get("name")
                        for s in subnets_raw
                        if isinstance(s, dict) and s.get("name")
                    ]
                    networks.append(
                        {
                            "declaration_type": "module",
                            "block_name": mod_name,
                            "source": src,
                            "vpc_name": attrs.get("name")
                            or attrs.get("network_name")
                            or mod_name,
                            "project_id": attrs.get("project_id"),
                            "subnets": subnet_names,
                            "shared_vpc_host": bool(
                                attrs.get("shared_vpc_host", False)
                            ),
                            "psa_configured": "psa_config" in attrs,
                            "file": rel_path,
                        }
                    )
    return networks


def inspect_landing_zone(
    repo_url: str,
    region: str = "us-central1",
    project_id: str = "",
    tool_context: Any | None = None,
) -> str:
    """Inspects a Landing Zone via public HTTPS Git AST or gcloud."""
    state = (
        getattr(tool_context, "state", None)
        if tool_context is not None
        else None
    )
    selected = (
        state.get("selected_workloads", []) if isinstance(state, dict) else []
    )

    discovered_networks: list[dict[str, Any]] = []
    report_notes: list[str] = []

    raw_url = (repo_url or "").strip()
    if raw_url.lower() not in {"", "skip", "none", "null"}:
        safe_url = validate_public_https_git_url(raw_url)
        git_bin = shutil.which("git")
        if not git_bin:
            raise RuntimeError(
                "git binary is required in PATH to clone a Git repository."
            )

        with tempfile.TemporaryDirectory() as tmp_dir:
            clone_dir = Path(tmp_dir) / "repo"
            proc = subprocess.run(
                [
                    git_bin,
                    "clone",
                    "--depth",
                    "1",
                    "--",
                    safe_url,
                    str(clone_dir),
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"Failed to clone '{safe_url}': {proc.stderr.strip()}"
                )
            discovered_networks.extend(parse_terraform_network_ast(clone_dir))
            if discovered_networks:
                report_notes.append(
                    f"Parsed {len(discovered_networks)} Terraform network "
                    f"definitions from {safe_url}."
                )
            else:
                report_notes.append(
                    f"Cloned {safe_url}, but no VPC or subnetwork HCL "
                    "declarations were found."
                )

    clean_proj = (project_id or "").strip()
    if not discovered_networks and clean_proj:
        if not _PROJECT_ID_RE.match(clean_proj):
            raise ValueError(f"Invalid GCP project_id '{clean_proj}'.")
        gcloud_bin = shutil.which("gcloud")
        if gcloud_bin:
            proc = subprocess.run(
                [
                    gcloud_bin,
                    "compute",
                    "networks",
                    "list",
                    "--project",
                    clean_proj,
                    "--format=json",
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode != 0:
                stderr_msg = proc.stderr.strip()
                report_notes.append(
                    f"Live gcloud network lookup for project '{clean_proj}' "
                    f"failed: {stderr_msg}"
                )
            elif proc.stdout.strip():
                for net in json.loads(proc.stdout):
                    routing_cfg = net.get("routingConfig") or {}
                    discovered_networks.append(
                        {
                            "declaration_type": "live_gcloud_vpc",
                            "vpc_name": net.get("name"),
                            "project_id": clean_proj,
                            "routing_mode": routing_cfg.get("routingMode"),
                            "subnets": net.get("subnetworks") or [],
                        }
                    )
                if discovered_networks:
                    report_notes.append(
                        f"Discovered {len(discovered_networks)} live VPC "
                        f"networks in project '{clean_proj}'."
                    )

    topology = "BROWNFIELD" if discovered_networks else "GREENFIELD"
    if isinstance(state, dict):
        state["landing_zone"] = {
            "topology": topology,
            "region": region,
            "project_id": clean_proj or None,
            "networks": discovered_networks,
        }

    return json.dumps(
        {
            "topology": topology,
            "region": region,
            "project_id": clean_proj or None,
            "networks": discovered_networks,
            "notes": report_notes,
            "selectedWorkloads": selected,
        },
        indent=2,
    )
