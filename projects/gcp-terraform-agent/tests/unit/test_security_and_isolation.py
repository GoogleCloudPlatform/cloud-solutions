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
"""Security, path traversal, SSRF, auth, and session isolation tests."""

import io
import zipfile
from pathlib import Path

import pytest
from app.fast_api_app import app
from app.tools.landing_zone import validate_public_https_git_url
from app.tools.terraform_validator import write_terraform_file
from app.tools.workspace import save_uploaded_estimate
from fastapi.testclient import TestClient
from tests.pdf_fixture import build_sample_pricing_pdf_bytes


def test_upload_blocks_path_traversal_and_invalid_payloads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORKSPACES_ROOT", str(tmp_path / "workspaces"))
    sample_pdf_bytes = build_sample_pricing_pdf_bytes()

    with pytest.raises(ValueError, match=r"Missing %PDF-|Invalid PDF payload"):
        save_uploaded_estimate(
            "bad.pdf", b"not a real pdf", session_id="sess-1"
        )

    with pytest.raises(ValueError, match="Unsupported file type"):
        save_uploaded_estimate("script.py", b"print(1)", session_id="sess-1")

    with pytest.raises(ValueError, match="Invalid session_id"):
        save_uploaded_estimate(
            "sample.pdf",
            sample_pdf_bytes,
            session_id="../escape",
        )

    saved = save_uploaded_estimate(
        "../../etc/passwd.pdf",
        sample_pdf_bytes,
        session_id="sess-1",
    )
    expected_parent = (tmp_path / "workspaces" / "sess-1" / "uploads").resolve()
    assert saved.parent == expected_parent


def test_git_url_validation_rejects_local_and_private_targets() -> None:
    for bad in [
        "file:///tmp/repo.git",
        "ext::sh -c id% .git",
        "ssh://git@github.com/org/repo.git",
        "https://user:pass@github.com/org/repo.git",
        "https://localhost/repo.git",
        "https://metadata.google.internal/repo.git",
        "https://169.254.169.254/repo.git",
        "https://10.0.0.5/repo.git",
    ]:
        with pytest.raises(ValueError):
            validate_public_https_git_url(bad)


def test_fastapi_session_isolation_and_bearer_auth(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORKSPACES_ROOT", str(tmp_path / "workspaces"))
    monkeypatch.delenv("PORTAL_API_TOKEN", raising=False)
    client = TestClient(app)

    portal_resp = client.get("/portal")
    assert portal_resp.status_code == 200
    assert "marked.min.js" not in portal_resp.text
    assert "function formatMarkdown(" in portal_resp.text

    write_terraform_file(
        "variables.tf",
        'variable "project_id" {\n  type = string\n}\n',
        session_id="alpha",
    )
    write_terraform_file(
        "variables.tf",
        (
            'variable "project_id" {\n  type = string\n}\n'
            'variable "env" {\n  type = string\n}\n'
        ),
        session_id="beta",
    )

    files_a = client.get("/api/files?session_id=alpha").json()
    files_b = client.get("/api/files?session_id=beta").json()
    assert 'variable "env"' not in files_a["variables.tf"]
    assert 'variable "env"' in files_b["variables.tf"]

    assert client.post("/api/cleanup?session_id=alpha").status_code == 200
    assert client.get("/api/files?session_id=alpha").json() == {}
    assert "variables.tf" in client.get("/api/files?session_id=beta").json()

    zip_resp = client.get("/api/download_zip?session_id=beta")
    assert zip_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
        assert "variables.tf" in zf.namelist()

    monkeypatch.setenv("PORTAL_API_TOKEN", "secret-token")
    assert client.get("/api/files?session_id=beta").status_code == 401
    assert (
        client.get(
            "/api/files?session_id=beta",
            headers={"Authorization": "Bearer secret-token"},
        ).status_code
        == 200
    )
