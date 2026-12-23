"""End-to-end multi-turn agent flow integration tests."""

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest
import requests
from requests.exceptions import RequestException
from tests.pdf_fixture import write_sample_pdf

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

HEADERS = {"Content-Type": "application/json"}


def get_free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def log_output(pipe: Any, log_func: Any) -> None:
    for line in iter(pipe.readline, ""):
        log_func(line.strip())


def start_server(temp_dir: str, port: int) -> subprocess.Popen[str]:
    command = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.fast_api_app:app",
        "--host",
        "0.0.0.0",
        "--port",
        str(port),
    ]
    env = os.environ.copy()
    env["INTEGRATION_TEST"] = "TRUE"
    env["WORKSPACES_ROOT"] = temp_dir
    env["PYTHONUNBUFFERED"] = "1"
    if "GOOGLE_CLOUD_PROJECT" not in env:
        env["GOOGLE_CLOUD_PROJECT"] = os.getenv(
            "TEST_GCP_PROJECT", "example-prod-01"
        )

    # Ensure tmp directory exists
    os.makedirs("tmp", exist_ok=True)
    stdout_file = open("tmp/server_stdout.log", "w", encoding="utf-8")
    stderr_file = open("tmp/server_stderr.log", "w", encoding="utf-8")

    process = subprocess.Popen(
        command,
        stdout=stdout_file,
        stderr=stderr_file,
        env=env,
    )
    process.stdout_file = stdout_file
    process.stderr_file = stderr_file
    return process


def wait_for_server(port: int, timeout: int = 90) -> bool:
    start_time = time.time()
    while time.time() - start_time < timeout:
        try:
            response = requests.get(f"http://127.0.0.1:{port}/docs", timeout=10)
            if response.status_code == 200:
                return True
        except RequestException:
            pass
        time.sleep(1)
    return False


def setup_mock_git_repo() -> str:
    temp_dir = tempfile.mkdtemp()
    mock_git_dir = os.path.join(temp_dir, "mock_repo.git")
    os.makedirs(mock_git_dir)

    # Git init
    subprocess.run(
        ["git", "init"], cwd=mock_git_dir, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=mock_git_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=mock_git_dir,
        check=True,
        capture_output=True,
    )

    # Create a dummy .tf file with a VPC declaration for Brownfield tests.
    tf_content = """
    module "vpc" {
      source = "github.com/GoogleCloudPlatform/cloud-foundation-fabric//modules/net-vpc?ref=v30.0.0"
      project_id = "mock-project"
      name = "mock-vpc"
      subnets = []
    }
    """
    with open(
        os.path.join(mock_git_dir, "main.tf"), "w", encoding="utf-8"
    ) as f:
        f.write(tf_content)

    # Commit
    subprocess.run(
        ["git", "add", "main.tf"],
        cwd=mock_git_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "commit", "-m", "initial commit"],
        cwd=mock_git_dir,
        check=True,
        capture_output=True,
    )

    return mock_git_dir


def test_agent_flow_e2e() -> None:
    port = get_free_port()
    base_url = f"http://127.0.0.1:{port}"
    stream_url = base_url + "/run_sse"
    mock_git_parent = None

    with tempfile.TemporaryDirectory() as temp_dir:
        logger.info(
            "Starting server on port %s with IAC_OUTPUT_DIR=%s",
            port,
            temp_dir,
        )
        server_process = start_server(temp_dir, port)
        if not wait_for_server(port):
            server_process.terminate()
            pytest.fail("Server failed to start")

        try:
            mock_git_dir = setup_mock_git_repo()
            mock_git_parent = os.path.dirname(mock_git_dir)

            user_id = "test_user_flow"
            session_url = f"{base_url}/apps/app/users/{user_id}/sessions"
            session_response = requests.post(
                session_url, headers=HEADERS, json={}, timeout=60
            )
            assert session_response.status_code == 200
            session_id = session_response.json()["id"]

            # Turn 1: Ingest PDF
            sample_pdf_path = str(
                write_sample_pdf(Path(temp_dir) / "sample.pdf")
            )
            assert os.path.exists(sample_pdf_path)

            prompt = f"Please parse the estimate PDF at {sample_pdf_path}"
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": prompt}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 1...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200

            events = []
            for line in response.iter_lines():
                if line:
                    line_str = line.decode("utf-8")
                    if line_str.startswith("data: "):
                        events.append(json.loads(line_str[6:]))

            last_text = ""
            for e in events:
                content = e.get("content")
                if content and content.get("parts"):
                    for part in content["parts"]:
                        if part.get("text"):
                            last_text += part["text"]

            logger.info("Turn 1 response: %s", last_text)
            assert (
                "Which specific resources" in last_text
                or "resource" in last_text.lower()
            )

            # Turn 2: Select resources
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": "Deploy all"}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 2...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200

            events = []
            for line in response.iter_lines():
                if line:
                    line_str = line.decode("utf-8")
                    if line_str.startswith("data: "):
                        events.append(json.loads(line_str[6:]))

            last_text = ""
            for e in events:
                content = e.get("content")
                if content and content.get("parts"):
                    for part in content["parts"]:
                        if part.get("text"):
                            last_text += part["text"]

            logger.info("Turn 2 response: %s", last_text)
            assert (
                "Git repository URL" in last_text or "git" in last_text.lower()
            )

            # Turn 3: Provide Git repository URL
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": mock_git_dir}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 3...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200

            events = []
            for line in response.iter_lines():
                if line:
                    line_str = line.decode("utf-8")
                    if line_str.startswith("data: "):
                        events.append(json.loads(line_str[6:]))

            last_text = ""
            for e in events:
                content = e.get("content")
                if content and content.get("parts"):
                    for part in content["parts"]:
                        if part.get("text"):
                            last_text += part["text"]

            logger.info("Turn 3 response: %s", last_text)
            assert (
                "Sizing & Assumption Review" in last_text
                or "sizing" in last_text.lower()
            )

            # Verify files
            generated_files = os.listdir(temp_dir)
            print(f"Generated files: {generated_files}")

            for f in generated_files:
                f_path = os.path.join(temp_dir, f)
                try:
                    with open(f_path, encoding="utf-8") as file_handle:
                        print(f"--- File: {f} ---")
                        print(file_handle.read())
                except OSError as e:
                    print(f"Failed to read file {f}: {e!s}")

            assert "variables.tf" in generated_files
            assert "backend.tf" in generated_files

            vars_content = ""
            with open(
                os.path.join(temp_dir, "variables.tf"), encoding="utf-8"
            ) as f:
                vars_content = f.read()

            assert 'variable "project_id"' in vars_content
            assert any(
                "variable" in line and "region" in line
                for line in vars_content.splitlines()
            )

            has_resources = False
            for f in generated_files:
                if f in ["variables.tf", "backend.tf"] or not f.endswith(".tf"):
                    continue
                has_resources = True
                f_path = os.path.join(temp_dir, f)
                try:
                    with open(f_path, encoding="utf-8") as file_handle:
                        content = file_handle.read()
                        assert (
                            'variable "project_id"' not in content
                        ), f"project_id declared inline in {f}"
                        assert (
                            'variable "region"' not in content
                        ), f"region declared inline in {f}"
                except Exception as e:
                    print(f"Failed to read file {f}: {e!s}")
                    raise e
            assert has_resources, "No resource-specific .tf files generated"

        finally:
            logger.info("Stopping server")
            server_process.terminate()
            server_process.wait()
            if hasattr(server_process, "stdout_file"):
                server_process.stdout_file.close()
            if hasattr(server_process, "stderr_file"):
                server_process.stderr_file.close()
            if mock_git_parent and os.path.exists(mock_git_parent):
                shutil.rmtree(mock_git_parent)


def test_agent_flow_private_git_retry() -> None:
    port = get_free_port()
    base_url = f"http://127.0.0.1:{port}"
    stream_url = base_url + "/run_sse"
    mock_git_parent = None

    with tempfile.TemporaryDirectory() as temp_dir:
        logger.info(
            "Starting server on port %s with IAC_OUTPUT_DIR=%s",
            port,
            temp_dir,
        )
        server_process = start_server(temp_dir, port)
        if not wait_for_server(port):
            server_process.terminate()
            pytest.fail("Server failed to start")

        try:
            mock_git_dir = setup_mock_git_repo()
            mock_git_parent = os.path.dirname(mock_git_dir)

            user_id = "test_user_flow_private"
            session_url = f"{base_url}/apps/app/users/{user_id}/sessions"
            session_response = requests.post(
                session_url, headers=HEADERS, json={}, timeout=60
            )
            assert session_response.status_code == 200
            session_id = session_response.json()["id"]

            # Turn 1: Ingest PDF
            sample_pdf_path = str(
                write_sample_pdf(Path(temp_dir) / "sample.pdf")
            )
            assert os.path.exists(sample_pdf_path)

            prompt = f"Please parse the estimate PDF at {sample_pdf_path}"
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": prompt}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 1...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200
            for _ in response.iter_lines():
                pass

            # Turn 2: Select resources
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": "Deploy all"}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 2...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200
            for _ in response.iter_lines():
                pass

            # Turn 3: Provide unreachable Git repository URL (should fail)
            private_git_url = (
                "https://github.com/example-org/"
                "nonexistent-private-landing-zone.git"
            )
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": private_git_url}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 3 (Private Git URL)...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200

            events = []
            for line in response.iter_lines():
                if line:
                    line_str = line.decode("utf-8")
                    if line_str.startswith("data: "):
                        evt = json.loads(line_str[6:])
                        print(
                            f"SSE EVENT: {json.dumps(evt, indent=2)}",
                            flush=True,
                        )
                        events.append(evt)

            last_text = ""
            for e in events:
                content = e.get("content")
                if content and content.get("parts"):
                    for part in content["parts"]:
                        if part.get("text"):
                            last_text += part["text"]
                if e.get("error"):
                    last_text += e["error"]

            print(f"Turn 3 response: {last_text}", flush=True)
            assert (
                "Failed to clone Git repository" in last_text
                or "private" in last_text.lower()
                or "public" in last_text.lower()
            )

            # Turn 4: Provide VALID Git repository URL (should succeed)
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": mock_git_dir}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 4 (Valid Git URL)...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200

            events = []
            for line in response.iter_lines():
                if line:
                    line_str = line.decode("utf-8")
                    if line_str.startswith("data: "):
                        events.append(json.loads(line_str[6:]))

            last_text = ""
            for e in events:
                content = e.get("content")
                if content and content.get("parts"):
                    for part in content["parts"]:
                        if part.get("text"):
                            last_text += part["text"]

            logger.info("Turn 4 response: %s", last_text)
            assert (
                "Sizing & Assumption Review" in last_text
                or "sizing" in last_text.lower()
            )

        finally:
            logger.info("Stopping server")
            server_process.terminate()
            server_process.wait()
            if hasattr(server_process, "stdout_file"):
                server_process.stdout_file.close()
            if hasattr(server_process, "stderr_file"):
                server_process.stderr_file.close()
            if mock_git_parent and os.path.exists(mock_git_parent):
                shutil.rmtree(mock_git_parent)


def test_agent_flow_skip_git() -> None:
    port = get_free_port()
    base_url = f"http://127.0.0.1:{port}"
    stream_url = base_url + "/run_sse"

    with tempfile.TemporaryDirectory() as temp_dir:
        logger.info(
            "Starting server on port %s with IAC_OUTPUT_DIR=%s",
            port,
            temp_dir,
        )
        server_process = start_server(temp_dir, port)
        if not wait_for_server(port):
            server_process.terminate()
            pytest.fail("Server failed to start")

        try:
            user_id = "test_user_flow_skip"
            session_url = f"{base_url}/apps/app/users/{user_id}/sessions"
            session_response = requests.post(
                session_url, headers=HEADERS, json={}, timeout=60
            )
            assert session_response.status_code == 200
            session_id = session_response.json()["id"]

            # Turn 1: Ingest PDF
            sample_pdf_path = str(
                write_sample_pdf(Path(temp_dir) / "sample.pdf")
            )
            assert os.path.exists(sample_pdf_path)

            prompt = f"Please parse the estimate PDF at {sample_pdf_path}"
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": prompt}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 1...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200
            for _ in response.iter_lines():
                pass

            # Turn 2: Select resources
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": "Deploy all"}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 2...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200
            for _ in response.iter_lines():
                pass

            # Turn 3: Skip Git repository URL
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": "skip"}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 3 (Skip Git)...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200

            events = []
            for line in response.iter_lines():
                if line:
                    line_str = line.decode("utf-8")
                    if line_str.startswith("data: "):
                        events.append(json.loads(line_str[6:]))

            last_text = ""
            for e in events:
                content = e.get("content")
                if content and content.get("parts"):
                    for part in content["parts"]:
                        if part.get("text"):
                            last_text += part["text"]

            logger.info("Turn 3 response: %s", last_text)
            assert (
                "Sizing & Assumption Review" in last_text
                or "sizing" in last_text.lower()
            )

        finally:
            logger.info("Stopping server")
            server_process.terminate()
            server_process.wait()
            if hasattr(server_process, "stdout_file"):
                server_process.stdout_file.close()
            if hasattr(server_process, "stderr_file"):
                server_process.stderr_file.close()


def test_agent_flow_subset_selection() -> None:
    port = get_free_port()
    base_url = f"http://127.0.0.1:{port}"
    stream_url = base_url + "/run_sse"

    with tempfile.TemporaryDirectory() as temp_dir:
        logger.info(
            "Starting server on port %s with IAC_OUTPUT_DIR=%s",
            port,
            temp_dir,
        )
        server_process = start_server(temp_dir, port)
        if not wait_for_server(port):
            server_process.terminate()
            pytest.fail("Server failed to start")

        try:
            user_id = "test_user_flow_subset"
            session_url = f"{base_url}/apps/app/users/{user_id}/sessions"
            session_response = requests.post(
                session_url, headers=HEADERS, json={}, timeout=60
            )
            assert session_response.status_code == 200
            session_id = session_response.json()["id"]

            # Turn 1: Ingest PDF
            sample_pdf_path = str(
                write_sample_pdf(Path(temp_dir) / "sample.pdf")
            )
            assert os.path.exists(sample_pdf_path)

            prompt = f"Please parse the estimate PDF at {sample_pdf_path}"
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": prompt}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 1...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200
            for _ in response.iter_lines():
                pass

            # Turn 2: Select PostgreSQL resources (11, 12, 13)
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": "Deploy 11, 12, 13"}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 2...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200
            for _ in response.iter_lines():
                pass

            # Turn 3: Skip Git
            data = {
                "app_name": "app",
                "user_id": user_id,
                "session_id": session_id,
                "new_message": {
                    "role": "user",
                    "parts": [{"text": "skip"}],
                },
                "streaming": True,
            }
            logger.info("Sending Turn 3 (Skip Git)...")
            response = requests.post(
                stream_url, headers=HEADERS, json=data, stream=True, timeout=300
            )
            assert response.status_code == 200

            events = []
            for line in response.iter_lines():
                if line:
                    line_str = line.decode("utf-8")
                    if line_str.startswith("data: "):
                        events.append(json.loads(line_str[6:]))

            last_text = ""
            for e in events:
                content = e.get("content")
                if content and content.get("parts"):
                    for part in content["parts"]:
                        if part.get("text"):
                            last_text += part["text"]

            logger.info("Turn 3 response: %s", last_text)
            assert "PostgreSQL" in last_text or "postgres" in last_text.lower()
            assert "GKE" not in last_text and "Kubernetes" not in last_text
            assert "Prediction" not in last_text and "Composer" not in last_text

            # Verify files
            generated_files = os.listdir(temp_dir)
            print(f"Generated files for subset: {generated_files}")

            assert "cloudsql.tf" in generated_files
            assert "variables.tf" in generated_files
            assert "backend.tf" in generated_files
            assert "gke.tf" not in generated_files
            assert "compute.tf" not in generated_files

        finally:
            logger.info("Stopping server")
            server_process.terminate()
            server_process.wait()
            if hasattr(server_process, "stdout_file"):
                server_process.stdout_file.close()
            if hasattr(server_process, "stderr_file"):
                server_process.stderr_file.close()
