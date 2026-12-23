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
"""Unit tests for Pricing Calculator PDF, CSV, and JSON parsing."""

import csv
import json
from pathlib import Path

import pytest
from app.tools.estimate_parser import (
    confirm_resource_selection,
    parse_estimate_file,
)
from app.tools.workspace import save_uploaded_estimate
from tests.pdf_fixture import build_sample_pricing_pdf_bytes


class _DummySession:
    def __init__(self, session_id: str) -> None:
        self.id = session_id


class _DummyContext:
    def __init__(self, session_id: str) -> None:
        self.session = _DummySession(session_id)
        self.state: dict = {}


def test_parse_sample_pdf_extracts_all_12_workloads_without_truncation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORKSPACES_ROOT", str(tmp_path / "workspaces"))
    saved = save_uploaded_estimate(
        filename="sample.pdf",
        payload=build_sample_pricing_pdf_bytes(),
        session_id="sess-pdf-1",
    )
    ctx = _DummyContext("sess-pdf-1")

    raw = parse_estimate_file(saved.name, tool_context=ctx)
    data = json.loads(raw)

    assert data["totalPages"] == 5
    workloads = data["discoveredWorkloads"]
    assert len(workloads) == 12
    names = [w["resource_name"] for w in workloads]
    assert "AI & ML" not in names
    assert "PostgreSQL - DEV" in names
    assert "PostgreSQL - PRD" in names

    pg_prd = next(
        w for w in workloads if w["resource_name"] == "PostgreSQL - PRD"
    )
    assert pg_prd["page"] == 5
    assert pg_prd["service"] == "Cloud SQL"
    assert pg_prd["attributes"]["machine_type"] == "db-perf-optimized-n-64"
    assert pg_prd["attributes"]["disk_gib"] == 1000
    assert pg_prd["attributes"]["ha_enabled"] is True
    assert pg_prd["attributes"]["edition"] == "ENTERPRISE_PLUS"
    assert len(data["fullExtractedText"]) > 8000


def test_parse_csv_estimate_deterministically(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORKSPACES_ROOT", str(tmp_path / "workspaces"))
    csv_path = tmp_path / "estimate.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["Service", "Description", "Region", "Machine type", "Monthly cost"]
        )
        writer.writerow(
            ["Cloud Run", "payments-api", "us-central1", "2 vCPU", "$140.00"]
        )
        writer.writerow(
            [
                "Cloud SQL",
                "orders-db",
                "southamerica-east1",
                "db-custom-4-16384",
                "$480.00",
            ]
        )

    saved = save_uploaded_estimate(
        filename="estimate.csv",
        payload=csv_path.read_bytes(),
        session_id="sess-csv-1",
    )
    ctx = _DummyContext("sess-csv-1")
    data = json.loads(parse_estimate_file(saved.name, tool_context=ctx))

    assert len(data["discoveredWorkloads"]) == 2
    assert data["discoveredWorkloads"][0]["service"] == "Cloud Run"
    assert data["discoveredWorkloads"][1]["service"] == "Cloud SQL"


def test_confirm_resource_selection_filters_by_index_or_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WORKSPACES_ROOT", str(tmp_path / "workspaces"))
    saved = save_uploaded_estimate(
        "sample.pdf",
        build_sample_pricing_pdf_bytes(),
        session_id="sess-sel",
    )
    ctx = _DummyContext("sess-sel")
    parse_estimate_file(saved.name, tool_context=ctx)

    res = json.loads(
        confirm_resource_selection(["10", "GKE - PRD"], tool_context=ctx)
    )
    names = [w["resource_name"] for w in res["selectedWorkloads"]]
    assert names == ["PostgreSQL - DEV", "GKE - PRD"]

    with pytest.raises(
        ValueError,
        match="None of the provided selections matched",
    ):
        confirm_resource_selection(["nonexistent-resource"], tool_context=ctx)
