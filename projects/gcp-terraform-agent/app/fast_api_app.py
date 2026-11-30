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
"""FastAPI web portal and ADK runtime entrypoint for gcp-terraform-agent."""

import hmac
import io
import json
import logging
import os
import zipfile
from typing import Annotated, Any

import google.auth
from app.app_utils.telemetry import setup_telemetry
from app.app_utils.typing import Feedback
from app.tools import (
    cleanup_session_workspace,
    parse_estimate_file,
    read_all_terraform_files,
    sanitize_session_id,
    save_uploaded_estimate,
    validate_terraform_workspace,
)
from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from google.adk.cli.fast_api import get_fast_api_app
from google.auth.exceptions import GoogleAuthError
from google.cloud import logging as google_cloud_logging

setup_telemetry()

is_integration_test = os.getenv("INTEGRATION_TEST") == "TRUE"

if is_integration_test:
    logging.basicConfig(level=logging.INFO)
    logger = logging.getLogger(__name__)
else:
    try:
        google.auth.default()
        logging_client = google_cloud_logging.Client()
        logger = logging_client.logger(__name__)
    except (GoogleAuthError, OSError):
        logging.basicConfig(level=logging.INFO)
        logger = logging.getLogger(__name__)

allow_origins = (
    os.getenv("ALLOW_ORIGINS", "").split(",")
    if os.getenv("ALLOW_ORIGINS")
    else None
)
logs_bucket_name = os.environ.get("LOGS_BUCKET_NAME")

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
session_service_uri = os.getenv("SESSION_SERVICE_URI") or None
artifact_service_uri = f"gs://{logs_bucket_name}" if logs_bucket_name else None

app: FastAPI = get_fast_api_app(
    agents_dir=AGENT_DIR,
    web=True,
    artifact_service_uri=artifact_service_uri,
    allow_origins=allow_origins,
    session_service_uri=session_service_uri,
    otel_to_cloud=not is_integration_test,
)
app.title = "gcp-terraform-agent"
app.description = (
    "Multi-agent Google Cloud CFF v60.0.0 Terraform portal and API"
)

app.mount(
    "/static",
    StaticFiles(directory=os.path.join(AGENT_DIR, "app", "static")),
    name="static",
)


def _require_optional_bearer(
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    expected = os.getenv("PORTAL_API_TOKEN", "").strip()
    if not expected:
        return
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token.")
    provided = authorization[len("Bearer ") :].strip()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=403, detail="Invalid bearer token.")


@app.get("/portal", response_class=HTMLResponse)
async def serve_portal() -> HTMLResponse:
    """Serves the web portal UI."""
    portal_path = os.path.join(AGENT_DIR, "app", "static", "index.html")
    with open(portal_path, encoding="utf-8") as handle:
        return HTMLResponse(content=handle.read())


@app.get("/api/files", dependencies=[Depends(_require_optional_bearer)])
async def api_get_files(
    session_id: Annotated[str, Query()] = "default",
) -> dict[str, str]:
    """Retrieves generated Terraform HCL files for the requested session."""
    try:
        sid = sanitize_session_id(session_id)
        return read_all_terraform_files(session_id=sid)
    except Exception as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


@app.post("/api/upload_pdf", dependencies=[Depends(_require_optional_bearer)])
async def api_upload_pdf(
    file: Annotated[UploadFile, File()],
    session_id: Annotated[str, Query()] = "default",
) -> dict[str, Any]:
    """Validates and parses a Pricing Calculator export in one session."""
    try:
        sid = sanitize_session_id(session_id)
        payload = await file.read()
        saved_path = save_uploaded_estimate(
            filename=file.filename or "",
            payload=payload,
            session_id=sid,
        )
        res_str = parse_estimate_file(str(saved_path), session_id=sid)
        return json.loads(res_str)
    except Exception as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


@app.post("/api/validate", dependencies=[Depends(_require_optional_bearer)])
async def api_validate(
    session_id: Annotated[str, Query()] = "default",
    run_init: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Validates generated HCL files in the specified session workspace."""
    try:
        sid = sanitize_session_id(session_id)
        return json.loads(
            validate_terraform_workspace(
                session_id=sid, run_terraform_init=run_init
            )
        )
    except Exception as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


@app.post("/feedback")
def collect_feedback(feedback: Feedback) -> dict[str, str]:
    """Collect and log user feedback."""
    if isinstance(logger, google_cloud_logging.Logger):
        logger.log_struct(feedback.model_dump(), severity="INFO")
    else:
        logger.info("Feedback received: %s", feedback.model_dump())
    return {"status": "success"}


@app.get(
    "/api/download_zip",
    dependencies=[Depends(_require_optional_bearer)],
)
async def api_download_zip(
    session_id: Annotated[str, Query()] = "default",
) -> StreamingResponse:
    """Streams generated Terraform files for one session as a ZIP archive."""
    try:
        sid = sanitize_session_id(session_id)
        files = read_all_terraform_files(session_id=sid)
        if not files:
            raise HTTPException(
                status_code=400,
                detail="No Terraform configurations generated in this session.",
            )

        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for filename, content in files.items():
                zip_file.writestr(filename, content)

        zip_buffer.seek(0)
        zip_name = f"gcp-terraform-cff-{sid}.zip"
        return StreamingResponse(
            zip_buffer,
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename={zip_name}"},
        )
    except HTTPException:
        raise
    except Exception as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


@app.post("/api/cleanup", dependencies=[Depends(_require_optional_bearer)])
async def api_cleanup(
    session_id: Annotated[str, Query()] = "default",
) -> dict[str, str]:
    """Removes generated IaC files for the specified session only."""
    try:
        sid = sanitize_session_id(session_id)
        cleanup_session_workspace(sid)
        return {
            "status": "success",
            "message": f"Cleared IaC workspace for session '{sid}'.",
        }
    except Exception as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
