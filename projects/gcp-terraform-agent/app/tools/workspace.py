"""Session-isolated workspace paths and sanitized upload/IaC helpers."""

import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ALLOWED_ESTIMATE_EXTENSIONS = {".pdf", ".csv", ".json"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def get_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def get_workspaces_root() -> Path:
    override = os.getenv("WORKSPACES_ROOT")
    if override:
        return Path(override).resolve()
    return (get_project_root() / "workspaces").resolve()


def sanitize_session_id(session_id: str | None) -> str:
    if not session_id:
        return "default"
    cleaned = session_id.strip()
    if not _SESSION_ID_RE.match(cleaned):
        raise ValueError(
            "Invalid session_id: must match ^[A-Za-z0-9_-]{1,64}$."
        )
    return cleaned


def resolve_session_id(
    tool_context: Any | None = None,
    session_id: str | None = None,
) -> str:
    if session_id:
        return sanitize_session_id(session_id)
    if tool_context is not None:
        session = getattr(tool_context, "session", None)
        ctx_id = getattr(session, "id", None) if session is not None else None
        if isinstance(ctx_id, str) and ctx_id:
            return sanitize_session_id(ctx_id)
        state = getattr(tool_context, "state", None)
        if isinstance(state, dict):
            state_id = state.get("session_id")
            if isinstance(state_id, str) and state_id:
                return sanitize_session_id(state_id)
    return "default"


def get_session_workspace(
    tool_context: Any | None = None,
    session_id: str | None = None,
) -> Path:
    """Returns an isolated per-session workspace root inside WORKSPACES_ROOT."""
    sid = resolve_session_id(tool_context=tool_context, session_id=session_id)
    root = get_workspaces_root()
    workspace = (root / sid).resolve()
    if not workspace.is_relative_to(root):
        raise ValueError("Resolved workspace escapes WORKSPACES_ROOT.")
    workspace.mkdir(parents=True, exist_ok=True)
    return workspace


def get_uploads_dir(
    tool_context: Any | None = None,
    session_id: str | None = None,
) -> Path:
    uploads = get_session_workspace(tool_context, session_id) / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    return uploads


def get_iac_dir(
    tool_context: Any | None = None,
    session_id: str | None = None,
) -> Path:
    override = os.getenv("IAC_OUTPUT_DIR")
    if override and session_id is None and tool_context is None:
        iac = Path(override).resolve()
        iac.mkdir(parents=True, exist_ok=True)
        return iac
    iac = get_session_workspace(tool_context, session_id) / "iac"
    iac.mkdir(parents=True, exist_ok=True)
    return iac


def save_uploaded_estimate(
    filename: str,
    payload: bytes,
    session_id: str,
) -> Path:
    """Validates extension, size, magic header, and basename before writing."""
    if not filename or filename.strip() == "":
        raise ValueError("Uploaded filename cannot be empty.")
    if len(payload) == 0:
        raise ValueError("Uploaded file is empty.")
    if len(payload) > MAX_UPLOAD_BYTES:
        raise ValueError(
            "Uploaded file exceeds maximum allowed size of "
            f"{MAX_UPLOAD_BYTES} bytes."
        )

    base = os.path.basename(filename.replace("\\", "/")).strip()
    if not base or base in {".", ".."} or "/" in base or "\\" in base:
        raise ValueError("Invalid upload filename.")

    ext = Path(base).suffix.lower()
    if ext not in ALLOWED_ESTIMATE_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '{ext}'. "
            "Allowed formats: .pdf, .csv, .json."
        )

    if ext == ".pdf" and not payload.startswith(b"%PDF-"):
        raise ValueError("Invalid PDF payload: missing %PDF- file signature.")

    safe_stem = (
        re.sub(r"[^A-Za-z0-9._-]+", "_", Path(base).stem).strip("._")
        or "estimate"
    )
    unique_name = f"{uuid.uuid4().hex[:8]}_{safe_stem}{ext}"

    uploads_dir = get_uploads_dir(session_id=session_id).resolve()
    target = (uploads_dir / unique_name).resolve()
    if not target.is_relative_to(uploads_dir):
        raise ValueError("Upload target path escapes session upload directory.")

    target.write_bytes(payload)
    return target


def cleanup_session_workspace(session_id: str) -> bool:
    """Removes generated IaC files for the specified session only."""
    iac_dir = get_iac_dir(session_id=session_id)
    if not iac_dir.exists():
        return False
    shutil.rmtree(iac_dir)
    iac_dir.mkdir(parents=True, exist_ok=True)
    return True
