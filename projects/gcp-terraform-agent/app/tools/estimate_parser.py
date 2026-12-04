"""Multi-page Pricing Calculator estimate parser (.pdf, .csv, .json)."""

import csv
import json
import re
from pathlib import Path
from typing import Any

import pypdf
from app.tools.cff_catalog import (
    CFF_MODULE_CATALOG,
    UNSUPPORTED_DIRECT_CFF_SERVICES,
)
from app.tools.workspace import get_uploads_dir, resolve_session_id

_WORKLOAD_HEADER_RE = re.compile(
    r"^(?P<name>.+?)\s+\((?P<product>.+)\)\s+"
    r"(?P<currency>\$|R\$)\s*(?P<amount>[\d,]+(?:\.\d+)?)\s*$"
)
_CATEGORY_LINE_RE = re.compile(
    r"^(AI\s*&\s*ML|COMPUTE|CONTAINERS|DATA ANALYTICS|DATABASES|"
    r"NETWORKING|OPERATIONS|SECURITY|SERVERLESS|STORAGE|"
    r"MANAGEMENT TOOLS)\s+(\$|R\$)",
    re.IGNORECASE,
)

_REGION_NAMES = {
    "southamerica-east1": "southamerica-east1",
    "sao paulo": "southamerica-east1",
    "us-central1": "us-central1",
    "iowa": "us-central1",
    "us-east1": "us-east1",
    "south carolina": "us-east1",
    "us-east4": "us-east4",
    "europe-west1": "europe-west1",
    "belgium": "europe-west1",
    "europe-west4": "europe-west4",
    "asia-southeast1": "asia-southeast1",
}


def _normalize_region(raw_line: str) -> str | None:
    lower = raw_line.lower()
    m = re.search(r"([a-z]+-[a-z]+\d+)", lower)
    if m:
        return m.group(1)
    for token, region_id in _REGION_NAMES.items():
        if token in lower:
            return region_id
    return None


def _map_product_to_service(product: str, title: str) -> tuple[str, list[str]]:
    combined = f"{product} {title}".lower()
    if "kubernetes engine" in combined or "gke" in combined:
        return "Kubernetes Engine (GKE)", [
            "gke-cluster-standard",
            "gke-nodepool",
            "net-vpc",
        ]
    if (
        "cloud sql" in combined
        or "postgresql" in combined
        or "mysql" in combined
    ):
        return "Cloud SQL", ["cloudsql-instance", "net-vpc"]
    if "compute engine" in combined or "virtual machine" in combined:
        return "Compute Engine", ["compute-vm", "net-vpc"]
    if "cloud storage" in combined or "bucket" in combined:
        return "Cloud Storage", ["gcs"]
    if "cloud run" in combined:
        return "Cloud Run", ["cloud-run-v2"]
    if "bigquery" in combined:
        return "BigQuery", ["bigquery-dataset"]
    if "pub/sub" in combined or "pubsub" in combined:
        return "Pub/Sub", ["pubsub"]
    if "composer" in combined or "airflow" in combined:
        return "Cloud Composer", []
    if "prediction" in combined or "vertex" in combined:
        return "Vertex AI Prediction", []
    return product.strip(), []


def _extract_attr_from_line(line: str, attrs: dict[str, Any]) -> None:
    lower = line.lower()
    if lower.startswith("machine type"):
        val = (
            line[len("Machine type") :].split("$")[0].replace("N/A", "").strip()
        )
        m = re.match(r"([a-z0-9-]+)", val)
        if m:
            attrs["machine_type"] = m.group(1)
        specs = re.search(r"vCPUs:\s*(\d+),\s*RAM:\s*([\d.]+\s*\w+)", val)
        if specs:
            attrs["vcpus"] = int(specs.group(1))
            attrs["ram"] = specs.group(2)
    elif lower.startswith("sql instance type"):
        val = (
            line[len("SQL instance type") :]
            .split("$")[0]
            .replace("N/A", "")
            .strip()
        )
        m = re.match(r"([a-z0-9-]+)", val)
        if m:
            attrs["machine_type"] = m.group(1)
        specs = re.search(r"vCPUs:\s*(\d+),\s*RAM:\s*([\d.]+\s*\w+)", val)
        if specs:
            attrs["vcpus"] = int(specs.group(1))
            attrs["ram"] = specs.group(2)
    elif lower.startswith("service type"):
        attrs["service_type"] = line[len("Service type") :].strip()
    elif lower.startswith("region") or lower.startswith("location"):
        region = _normalize_region(line)
        if region:
            attrs["region"] = region
    elif lower.startswith("cloud sql edition"):
        val = (
            line[len("Cloud SQL Edition") :]
            .replace("N/A", "")
            .strip()
            .upper()
            .replace(" ", "_")
        )
        if val:
            attrs["edition"] = val
    elif lower.startswith("enable high availability configuration"):
        attrs["ha_enabled"] = "true" in lower
    elif lower.startswith("storage type"):
        val = line[len("Storage Type") :].replace("N/A", "").strip().upper()
        if val:
            attrs["disk_type"] = (
                f"PD_{val}" if not val.startswith("PD_") else val
            )
    elif lower.startswith("storage (provisioned amount)") or lower.startswith(
        "boot disk size"
    ):
        m = re.search(r"(\d+)\s*GiB", line, re.IGNORECASE)
        if m:
            attrs["disk_gib"] = int(m.group(1))
    elif lower.startswith("number of nodes") or lower.startswith(
        "number of instances"
    ):
        m = re.search(r"(?:Nodes|Instances)\s*(\d+)", line, re.IGNORECASE)
        if m:
            attrs["count"] = int(m.group(1))
    elif lower.startswith("accelerator") and not lower.startswith(
        "accelerator type"
    ):
        val = (
            line[len("Accelerator") :].split("$")[0].replace("N/A", "").strip()
        )
        if val:
            attrs["accelerator"] = val
    elif lower.startswith("number of gpus"):
        m = re.search(r"GPUs\s*(\d+)", line, re.IGNORECASE)
        if m:
            attrs["gpu_count"] = int(m.group(1))
    elif lower.startswith("gpu model"):
        val = line[len("GPU Model") :].replace("N/A", "").strip()
        if val:
            attrs["gpu_model"] = val


def _parse_pdf_pages(
    target_path: Path,
) -> tuple[list[dict[str, Any]], int, str]:
    reader = pypdf.PdfReader(str(target_path))
    workloads: list[dict[str, Any]] = []
    page_texts: list[str] = []
    current: dict[str, Any] | None = None

    for page_idx, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        if text.strip():
            page_texts.append(f"--- PAGE {page_idx} ---\n{text.strip()}")

        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if _CATEGORY_LINE_RE.match(line) or line.lower().startswith(
                "total estimated cost"
            ):
                current = None
                continue

            header_match = _WORKLOAD_HEADER_RE.match(line)
            if header_match:
                res_name = header_match.group("name").strip()
                product = header_match.group("product").strip()
                currency = header_match.group("currency")
                amount = header_match.group("amount")
                price = f"{currency}{amount}"
                canonical_svc, cff_modules = _map_product_to_service(
                    product, res_name
                )
                current = {
                    "resource_name": res_name,
                    "product_raw": product,
                    "service": canonical_svc,
                    "cff_modules": cff_modules,
                    "cff_supported": len(cff_modules) > 0
                    and canonical_svc not in UNSUPPORTED_DIRECT_CFF_SERVICES,
                    "price": price,
                    "page": page_idx,
                    "attributes": {},
                }
                workloads.append(current)
                continue

            if current is not None:
                _extract_attr_from_line(line, current["attributes"])

    return workloads, len(reader.pages), "\n\n".join(page_texts)


def _parse_csv_file(target_path: Path) -> list[dict[str, Any]]:
    workloads: list[dict[str, Any]] = []
    with target_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for idx, row in enumerate(reader, start=1):
            norm = {
                str(k).strip().lower(): (v or "").strip()
                for k, v in row.items()
                if k
            }
            product = (
                norm.get("service type")
                or norm.get("service")
                or norm.get("product")
                or ""
            )
            product_label = product or "Resource"
            name = (
                norm.get("description")
                or norm.get("resource name")
                or norm.get("name")
                or f"{product_label} #{idx}"
            )
            if not product and not norm.get("description"):
                continue
            svc, cff_modules = _map_product_to_service(product, name)
            price = (
                norm.get("monthly cost")
                or norm.get("cost")
                or norm.get("estimated cost")
                or "N/A"
            )
            attrs: dict[str, Any] = {}
            if norm.get("region") or norm.get("location"):
                reg = _normalize_region(
                    norm.get("region") or norm.get("location", "")
                )
                if reg:
                    attrs["region"] = reg
            if norm.get("machine type") or norm.get("tier"):
                attrs["machine_type"] = norm.get("machine type") or norm.get(
                    "tier"
                )
            workloads.append(
                {
                    "resource_name": name,
                    "product_raw": product or svc,
                    "service": svc,
                    "cff_modules": cff_modules,
                    "cff_supported": len(cff_modules) > 0,
                    "price": price,
                    "page": idx,
                    "attributes": attrs,
                }
            )
    return workloads


def _parse_json_file(target_path: Path) -> list[dict[str, Any]]:
    data = json.loads(target_path.read_text(encoding="utf-8"))
    items = (
        data
        if isinstance(data, list)
        else data.get("workloads") or data.get("resources") or []
    )
    workloads: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        product = str(item.get("service") or item.get("product") or "")
        name = str(
            item.get("resource_name") or item.get("name") or f"Resource #{idx}"
        )
        svc, cff_modules = _map_product_to_service(product, name)
        workloads.append(
            {
                "resource_name": name,
                "product_raw": product or svc,
                "service": svc,
                "cff_modules": cff_modules,
                "cff_supported": len(cff_modules) > 0,
                "price": str(item.get("price") or "N/A"),
                "page": int(item.get("page") or idx),
                "attributes": dict(item.get("attributes") or {}),
            }
        )
    return workloads


def _resolve_estimate_path(
    file_input: str | None,
    tool_context: Any | None,
    session_id: str | None,
) -> Path:
    uploads_dir = get_uploads_dir(
        tool_context=tool_context, session_id=session_id
    ).resolve()
    if file_input and file_input.strip():
        candidate = Path(file_input.strip())
        if not candidate.is_absolute():
            candidate = (uploads_dir / candidate).resolve()
        else:
            candidate = candidate.resolve()
        if not candidate.exists():
            raise ValueError(f"Estimate file not found: {file_input}")
        return candidate

    matches = sorted(
        [
            p
            for p in uploads_dir.iterdir()
            if p.is_file() and p.suffix.lower() in {".pdf", ".csv", ".json"}
        ],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not matches:
        raise ValueError(
            "No estimate file (.pdf, .csv, or .json) found in this "
            "session's upload workspace."
        )
    return matches[0]


def parse_estimate_file(
    file_input: str | None = None,
    tool_context: Any | None = None,
    session_id: str | None = None,
) -> str:
    """Parses a Pricing Calculator export (.pdf, .csv, or .json)."""
    target_path = _resolve_estimate_path(file_input, tool_context, session_id)
    ext = target_path.suffix.lower()
    if ext not in {".pdf", ".csv", ".json"}:
        raise ValueError(
            f"Unsupported estimate format '{ext}'. "
            "Upload a .pdf, .csv, or .json export."
        )

    total_pages = 1
    full_text = ""
    if ext == ".pdf":
        workloads, total_pages, full_text = _parse_pdf_pages(target_path)
    elif ext == ".csv":
        workloads = _parse_csv_file(target_path)
    else:
        workloads = _parse_json_file(target_path)

    if not workloads:
        raise ValueError(
            f"No valid Google Cloud workloads could be parsed from "
            f"'{target_path.name}'. Export the Pricing Calculator Detailed "
            "View PDF, CSV, or JSON."
        )

    sid = resolve_session_id(tool_context=tool_context, session_id=session_id)
    if tool_context is not None and isinstance(
        getattr(tool_context, "state", None), dict
    ):
        tool_context.state["session_id"] = sid
        tool_context.state["extracted_workloads"] = workloads
        tool_context.state["selected_workloads"] = workloads

    return json.dumps(
        {
            "sessionId": sid,
            "sourceFile": target_path.name,
            "totalPages": total_pages,
            "discoveredWorkloads": workloads,
            "supportedCffModules": sorted(CFF_MODULE_CATALOG),
            "fullExtractedText": full_text,
        }
    )


def confirm_resource_selection(
    selected_resource_names: list[str],
    tool_context: Any | None = None,
) -> str:
    """Stores explicit workload selection in per-session ToolContext state."""
    if not selected_resource_names:
        raise ValueError(
            "Specify at least one resource name or number to deploy."
        )

    state = (
        getattr(tool_context, "state", None)
        if tool_context is not None
        else None
    )
    extracted: list[dict[str, Any]] = (
        list(state.get("extracted_workloads", []))
        if isinstance(state, dict)
        else []
    )

    if not extracted:
        selected = [
            {"resource_name": n.strip()}
            for n in selected_resource_names
            if n.strip()
        ]
    else:
        tokens = [
            t.strip()
            for item in selected_resource_names
            for t in item.split(",")
            if t.strip()
        ]
        if any(tok.lower() in {"all", "deploy all", "*"} for tok in tokens):
            selected = extracted
        else:
            filtered: list[dict[str, Any]] = []
            seen: set[str] = set()
            for tok in tokens:
                if tok.isdigit():
                    idx = int(tok) - 1
                    if 0 <= idx < len(extracted):
                        item = extracted[idx]
                        key = item["resource_name"].lower()
                        if key not in seen:
                            seen.add(key)
                            filtered.append(item)
                else:
                    for item in extracted:
                        name = str(item.get("resource_name", ""))
                        if (
                            tok.lower() in name.lower()
                            and name.lower() not in seen
                        ):
                            seen.add(name.lower())
                            filtered.append(item)
            if not filtered:
                raise ValueError(
                    "None of the provided selections matched extracted "
                    "workloads. Pass 1-based numbers, exact names, or 'all'."
                )
            selected = filtered

    if isinstance(state, dict):
        state["selected_workloads"] = selected

    return json.dumps(
        {
            "status": "selected",
            "selectedWorkloads": selected,
            "next_agent": "context_validator",
        }
    )
