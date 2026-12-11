"""Cloud Foundation Fabric v60.0.0 catalog and module source validator."""

import io
import json
from typing import Any

import hcl2
from lark.exceptions import LarkError

CFF_REF = "v60.0.0"
CFF_MODULE_BASE = (
    "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules"
)

CFF_MODULE_CATALOG: dict[str, dict[str, Any]] = {
    "net-vpc": {
        "source": f"{CFF_MODULE_BASE}/net-vpc?ref={CFF_REF}",
        "default_file": "network.tf",
        "required_vars": ["name", "project_id"],
        "key_vars": {
            "name": "string",
            "project_id": "string",
            "subnets": (
                "list(object({ name, region, ip_cidr_range, "
                "secondary_ip_ranges? }))"
            ),
            "psa_config": (
                "list(object({ ranges, export_routes?, "
                "import_routes?, peering_config? }))"
            ),
            "create_googleapis_routes": (
                "object({ directpath?, private?, restricted? })"
            ),
        },
        "outputs": ["id", "name", "self_link", "subnet_self_links"],
    },
    "net-vpc-firewall": {
        "source": f"{CFF_MODULE_BASE}/net-vpc-firewall?ref={CFF_REF}",
        "default_file": "firewall.tf",
        "required_vars": ["project_id", "network"],
        "key_vars": {
            "project_id": "string",
            "network": "string (VPC self_link or name)",
            "ingress_rules": "map(object(...))",
            "egress_rules": "map(object(...))",
        },
        "outputs": ["id", "rules"],
    },
    "gke-cluster-standard": {
        "source": f"{CFF_MODULE_BASE}/gke-cluster-standard?ref={CFF_REF}",
        "default_file": "gke.tf",
        "required_vars": ["name", "project_id", "location", "vpc_config"],
        "key_vars": {
            "name": "string",
            "project_id": "string",
            "location": "string (region or zone)",
            "vpc_config": (
                "object({ network, subnetwork, secondary_range_blocks? / "
                "secondary_range_names? })"
            ),
            "access_config": (
                "object({ private_nodes?, master_ipv4_cidr_block?, "
                "ip_access? })"
            ),
            "default_nodepool": (
                "object({ remove_pool = true, initial_node_count = 1 })"
            ),
            "deletion_protection": "bool",
        },
        "outputs": ["id", "name", "location", "endpoint", "ca_certificate"],
    },
    "gke-cluster-autopilot": {
        "source": f"{CFF_MODULE_BASE}/gke-cluster-autopilot?ref={CFF_REF}",
        "default_file": "gke.tf",
        "required_vars": ["name", "project_id", "location", "vpc_config"],
        "key_vars": {
            "name": "string",
            "project_id": "string",
            "location": "string",
            "vpc_config": (
                "object({ network, subnetwork, secondary_range_blocks? / "
                "secondary_range_names? })"
            ),
            "access_config": (
                "object({ private_nodes?, master_ipv4_cidr_block? })"
            ),
            "deletion_protection": "bool",
        },
        "outputs": ["id", "name", "location", "endpoint", "ca_certificate"],
    },
    "gke-nodepool": {
        "source": f"{CFF_MODULE_BASE}/gke-nodepool?ref={CFF_REF}",
        "default_file": "gke.tf",
        "required_vars": ["project_id", "location", "cluster_name"],
        "key_vars": {
            "name": "string",
            "project_id": "string",
            "location": "string",
            "cluster_name": "string",
            "cluster_id": "string",
            "node_count": "object({ initial = number, current? = number })",
            "node_config": (
                "object({ machine_type?, disk_size_gb?, disk_type?, "
                "local_ssd_count?, guest_accelerator? })"
            ),
        },
        "outputs": ["id", "name", "service_account_email"],
    },
    "cloudsql-instance": {
        "source": f"{CFF_MODULE_BASE}/cloudsql-instance?ref={CFF_REF}",
        "default_file": "cloudsql.tf",
        "required_vars": [
            "name",
            "project_id",
            "region",
            "database_version",
            "tier",
            "network_config",
        ],
        "key_vars": {
            "name": "string",
            "project_id": "string",
            "region": "string",
            "database_version": "string (e.g. POSTGRES_16, MYSQL_8_0)",
            "tier": ("string (e.g. db-perf-optimized-n-48, db-custom-4-16384)"),
            "edition": "string (ENTERPRISE or ENTERPRISE_PLUS)",
            "availability_type": "string (ZONAL or REGIONAL)",
            "disk_size": "number",
            "disk_type": "string (PD_SSD or PD_HDD)",
            "network_config": (
                "object({ connectivity = { private_network? / "
                "psa_config = { private_network }, public_ipv4? } })"
            ),
            "backup_configuration": (
                "object({ enabled = true, " "point_in_time_recovery_enabled? })"
            ),
        },
        "outputs": ["id", "name", "connection_name", "instances"],
    },
    "compute-vm": {
        "source": f"{CFF_MODULE_BASE}/compute-vm?ref={CFF_REF}",
        "default_file": "compute.tf",
        "required_vars": ["name", "project_id", "zone", "network_interfaces"],
        "key_vars": {
            "name": "string",
            "project_id": "string",
            "zone": "string",
            "instance_type": "string (NOT machine_type; e.g. e2-standard-4)",
            "network_interfaces": (
                "list(object({ network, subnetwork, nat? = false }))"
            ),
            "boot_disk": (
                "object({ initialize_params = { size?, type? }, "
                "source = { image } })"
            ),
            "gpu": "object({ count = number, type = string })",
            "service_account": "object({ email?, auto_create? = true })",
        },
        "outputs": ["id", "name", "internal_ip", "external_ip", "self_link"],
    },
    "gcs": {
        "source": f"{CFF_MODULE_BASE}/gcs?ref={CFF_REF}",
        "default_file": "storage.tf",
        "required_vars": ["name", "project_id", "location"],
        "key_vars": {
            "name": "string",
            "project_id": "string",
            "location": "string",
            "storage_class": "string (STANDARD, NEARLINE, COLDLINE, ARCHIVE)",
            "uniform_bucket_level_access": "bool (default true)",
            "versioning": "bool",
        },
        "outputs": ["id", "name", "bucket", "url"],
    },
    "cloud-run-v2": {
        "source": f"{CFF_MODULE_BASE}/cloud-run-v2?ref={CFF_REF}",
        "default_file": "cloudrun.tf",
        "required_vars": ["name", "project_id", "region", "containers"],
        "key_vars": {
            "name": "string",
            "project_id": "string",
            "region": "string",
            "containers": (
                "map(object({ image = string, resources? = object(...) }))"
            ),
            "deletion_protection": "bool",
        },
        "outputs": ["id", "service", "resource_name", "service_account_email"],
    },
    "bigquery-dataset": {
        "source": f"{CFF_MODULE_BASE}/bigquery-dataset?ref={CFF_REF}",
        "default_file": "bigquery.tf",
        "required_vars": ["id", "project_id", "location"],
        "key_vars": {
            "id": "string",
            "project_id": "string",
            "location": "string",
            "friendly_name": "string",
        },
        "outputs": ["id", "dataset_id", "self_link"],
    },
    "pubsub": {
        "source": f"{CFF_MODULE_BASE}/pubsub?ref={CFF_REF}",
        "default_file": "pubsub.tf",
        "required_vars": ["name", "project_id"],
        "key_vars": {
            "name": "string",
            "project_id": "string",
            "regions": "list(string)",
            "subscriptions": "map(object(...))",
        },
        "outputs": ["id", "topic", "subscriptions"],
    },
}

UNSUPPORTED_DIRECT_CFF_SERVICES = {
    "Cloud Composer",
    "Managed Service for Apache Airflow (formerly Cloud Composer)",
    "Vertex AI Prediction",
    "Prediction",
}


def get_cff_module_catalog() -> str:
    """Returns CFF v60.0.0 module schemas and supported mappings."""
    return json.dumps(
        {
            "cff_ref": CFF_REF,
            "module_base": CFF_MODULE_BASE,
            "modules": CFF_MODULE_CATALOG,
            "services_without_direct_module": sorted(
                UNSUPPORTED_DIRECT_CFF_SERVICES
            ),
        },
        indent=2,
    )


def validate_cff_module_sources(tf_contents: dict[str, str]) -> list[str]:
    """Verifies module sources use valid CFF v60.0.0 paths."""
    errors: list[str] = []
    supported = ", ".join(sorted(CFF_MODULE_CATALOG))
    for filename, content in tf_contents.items():
        if not filename.endswith(".tf"):
            continue
        try:
            parsed = hcl2.load(io.StringIO(content))
        except (LarkError, ValueError) as err:
            errors.append(f"{filename}: HCL syntax error: {err}")
            continue

        for mod_block in parsed.get("module", []):
            for mod_name, cfg in mod_block.items():
                if not isinstance(cfg, dict):
                    continue
                src = cfg.get("source")
                if not isinstance(src, str):
                    errors.append(
                        f"{filename} module.{mod_name}: missing string source."
                    )
                    continue
                if "version" in cfg and src.startswith("github.com/"):
                    errors.append(
                        f"{filename} module.{mod_name}: remove 'version' "
                        "attribute when using Git source."
                    )
                if "cloud-foundation-fabric" not in src:
                    errors.append(
                        f"{filename} module.{mod_name}: source '{src}' must "
                        f"use '{CFF_MODULE_BASE}/<module>?ref={CFF_REF}'."
                    )
                    continue
                mod_tail = src.split("//modules/")[-1]
                mod_key, _, ref_part = mod_tail.partition("?ref=")
                if mod_key not in CFF_MODULE_CATALOG:
                    errors.append(
                        f"{filename} module.{mod_name}: unknown or deprecated "
                        f"CFF module '{mod_key}'. "
                        f"Supported modules: {supported}"
                    )
                elif ref_part != CFF_REF:
                    errors.append(
                        f"{filename} module.{mod_name}: expected "
                        f"'?ref={CFF_REF}', got '?ref={ref_part}'."
                    )
    return errors
