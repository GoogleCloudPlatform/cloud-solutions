"""HCL AST validation, CFF compliance, and Terraform compiler checks."""

import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import hcl2
from app.tools.cff_catalog import validate_cff_module_sources
from app.tools.workspace import get_iac_dir
from lark.exceptions import LarkError

_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_ALLOWED_EXTS = (".tf", ".tfvars", ".tf.example", ".tfvars.example")

DEFAULT_VERSIONS_TF = """terraform {
  required_version = ">= 1.8.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 8.10.0, < 9.0.0"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = ">= 8.10.0, < 9.0.0"
    }
  }
}
"""

DEFAULT_PROVIDERS_TF = """provider "google" {
  project = var.project_id
  region  = var.region
}

provider "google-beta" {
  project = var.project_id
  region  = var.region
}
"""

DEFAULT_BACKEND_EXAMPLE_TF = """terraform {
  backend "gcs" {
    bucket = "REPLACE_WITH_YOUR_TFSTATE_BUCKET"
    prefix = "terraform/state"
  }
}
"""


def _strip_hcl_comments(text: str) -> str:
    """Removes standalone HCL comment lines (#, //, /* ... */)."""
    cleaned = re.sub(r"/\*[\s\S]*?\*/\n*", "", text)
    lines = [
        line
        for line in cleaned.splitlines()
        if line.strip() and not line.lstrip().startswith(("#", "//"))
    ]
    return "\n".join(lines) + ("\n" if lines else "")


def _ensure_baseline_files(iac_dir: Path) -> None:
    versions_path = iac_dir / "versions.tf"
    if not versions_path.exists():
        versions_path.write_text(DEFAULT_VERSIONS_TF, encoding="utf-8")

    providers_path = iac_dir / "providers.tf"
    if not providers_path.exists():
        providers_path.write_text(DEFAULT_PROVIDERS_TF, encoding="utf-8")

    backend_ex = iac_dir / "backend.tf.example"
    if not backend_ex.exists():
        backend_ex.write_text(DEFAULT_BACKEND_EXAMPLE_TF, encoding="utf-8")


def write_terraform_file(
    filename: str,
    content: str,
    tool_context: Any | None = None,
    session_id: str | None = None,
) -> str:
    """Writes comment-free CFF Terraform files into the session workspace."""
    base = os.path.basename(filename.strip())
    if (
        not base
        or not _FILENAME_RE.match(base)
        or not base.endswith(_ALLOWED_EXTS)
    ):
        allowed = ", ".join(_ALLOWED_EXTS)
        raise ValueError(
            f"Invalid Terraform filename {filename!r}. "
            f"Must match ^[A-Za-z0-9._-]+$ and end with {allowed}."
        )

    iac_dir = get_iac_dir(
        tool_context=tool_context, session_id=session_id
    ).resolve()
    target_path = (iac_dir / base).resolve()
    if not target_path.is_relative_to(iac_dir):
        raise ValueError("Target Terraform path escapes session IaC directory.")

    clean_content = _strip_hcl_comments(content)
    if base.endswith(".tf"):
        hcl2.load(io.StringIO(clean_content))

    target_path.write_text(clean_content, encoding="utf-8")
    _ensure_baseline_files(iac_dir)

    return json.dumps(
        {
            "status": "written",
            "file": base,
            "workspace_files": sorted(
                p.name for p in iac_dir.iterdir() if p.is_file()
            ),
        }
    )


def read_all_terraform_files(
    tool_context: Any | None = None,
    session_id: str | None = None,
) -> dict[str, str]:
    """Reads all generated Terraform files from the session IaC workspace."""
    iac_dir = get_iac_dir(tool_context=tool_context, session_id=session_id)
    files_content: dict[str, str] = {}
    if iac_dir.exists():
        for filepath in sorted(iac_dir.iterdir()):
            if filepath.is_file() and filepath.name.endswith(_ALLOWED_EXTS):
                files_content[filepath.name] = filepath.read_text(
                    encoding="utf-8"
                )
    return files_content


def validate_terraform_workspace(
    tool_context: Any | None = None,
    session_id: str | None = None,
    run_terraform_init: bool = True,
) -> str:
    """Runs CFF v60.0.0 checks, HCL parsing, and Terraform CLI validation."""
    iac_dir = get_iac_dir(tool_context=tool_context, session_id=session_id)
    tf_contents = read_all_terraform_files(
        tool_context=tool_context, session_id=session_id
    )
    tf_only = {k: v for k, v in tf_contents.items() if k.endswith(".tf")}

    if not tf_only:
        return json.dumps(
            {
                "valid": False,
                "errors": ["No .tf files found in session workspace."],
            }
        )

    errors: list[str] = []
    warnings: list[str] = []

    if "variables.tf" not in tf_only:
        errors.append("Missing required central 'variables.tf'.")
    if "providers.tf" not in tf_only:
        errors.append("Missing required 'providers.tf'.")
    if "versions.tf" not in tf_only:
        errors.append("Missing required 'versions.tf'.")

    seen_vars: dict[str, str] = {}
    for fname, body in tf_only.items():
        try:
            parsed = hcl2.load(io.StringIO(body))
        except (LarkError, ValueError) as err:
            errors.append(f"{fname}: HCL parse error: {err}")
            continue

        for var_block in parsed.get("variable", []):
            for var_name in var_block:
                if var_name in seen_vars:
                    prev_file = seen_vars[var_name]
                    errors.append(
                        f"Duplicate variable '{var_name}' "
                        f"declared in {fname} and {prev_file}."
                    )
                else:
                    seen_vars[var_name] = fname

    if "project_id" not in seen_vars:
        errors.append(
            "Central variables.tf must declare 'variable \"project_id\"'."
        )

    errors.extend(validate_cff_module_sources(tf_only))

    tf_bin = shutil.which("terraform")
    fmt_ok: bool | None = None
    validate_ok: bool | None = None

    if tf_bin:
        fmt_proc = subprocess.run(
            [tf_bin, "fmt", "-check", "-no-color"],
            cwd=str(iac_dir),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        fmt_ok = fmt_proc.returncode == 0
        if not fmt_ok:
            subprocess.run(
                [tf_bin, "fmt", "-no-color"],
                cwd=str(iac_dir),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            fmt_ok = True
            warnings.append(
                "Formatted workspace .tf files with 'terraform fmt'."
            )

        if run_terraform_init and not errors:
            init_proc = subprocess.run(
                [tf_bin, "init", "-backend=false", "-input=false", "-no-color"],
                cwd=str(iac_dir),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if init_proc.returncode != 0:
                detail = init_proc.stderr.strip() or init_proc.stdout.strip()
                errors.append(f"terraform init failed: {detail}")
                validate_ok = False
            else:
                val_proc = subprocess.run(
                    [tf_bin, "validate", "-no-color"],
                    cwd=str(iac_dir),
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                validate_ok = val_proc.returncode == 0
                if not validate_ok:
                    detail = val_proc.stderr.strip() or val_proc.stdout.strip()
                    errors.append(f"terraform validate failed: {detail}")
    else:
        warnings.append(
            "terraform binary not found in PATH; skipped CLI fmt/validate."
        )

    return json.dumps(
        {
            "valid": len(errors) == 0,
            "files": sorted(tf_contents),
            "fmt_ok": fmt_ok,
            "terraform_validate_ok": validate_ok,
            "errors": errors,
            "warnings": warnings,
        },
        indent=2,
    )
