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

"""Tests of quota snapshots and quota values."""

import json
import pathlib
import tempfile
import unittest
from collections.abc import Mapping

from preflight.models import PreflightError
from preflight.quotas import (
    RegionQuota,
    find_region_quota,
    load_quota_snapshots,
    merge_region_quota,
    parse_region_document,
)
from preflight.values import MAX_REPORT_TEXT_LENGTH

from .helpers import region_document


class QuotaSnapshotTest(unittest.TestCase):
    """Tests of quota snapshot parsing, merging, and lookup."""

    def test_self_link_and_metric_aliases(self) -> None:
        quota = parse_region_document(
            region_document(
                ("HYPERDISK_BALANCED_GB", 81920.0, 10.0),
                ("hdb-total-iops", -1.0, 0.0),
                project="proj-a",
            ),
            "test",
        )
        self.assertEqual(quota.project_id, "proj-a")
        self.assertEqual(quota.metrics["HDB_TOTAL_GB"].usage, 10.0)
        self.assertIn("HDB_TOTAL_IOPS", quota.metrics)

    def find(
        self,
        quotas: Mapping[tuple[str, str], RegionQuota],
        project_id: str,
    ) -> RegionQuota:
        """Returns the us-central1 quota of a project or fails the test."""
        quota = find_region_quota(quotas, project_id, "us-central1")
        if quota is None:
            self.fail(f"no us-central1 quota for {project_id}")
        return quota

    def test_project_values_override_wildcard_values(self) -> None:
        quotas: dict[tuple[str, str], RegionQuota] = {}
        for document in (
            region_document(
                ("HDB_TOTAL_GB", 81920.0, 0.0), ("CPUS", 24.0, 0.0)
            ),
            region_document(("HDB_TOTAL_GB", 20480.0, 5.0), project="proj-a"),
        ):
            merge_region_quota(quotas, parse_region_document(document, "test"))
        merged = self.find(quotas, "proj-a")
        self.assertEqual(merged.metrics["HDB_TOTAL_GB"].limit, 20480.0)
        self.assertIn("CPUS", merged.metrics)
        other = self.find(quotas, "proj-b")
        self.assertEqual(other.metrics["HDB_TOTAL_GB"].limit, 81920.0)
        self.assertIsNone(find_region_quota(quotas, "proj-a", "europe-west4"))

    def test_snapshot_files_and_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = pathlib.Path(temp_dir) / "snapshot.json"
            quota = parse_region_document(
                region_document(("HDB_TOTAL_GB", 100.0, 1.0), project="proj-a"),
                "test",
            )
            path.write_text(json.dumps([quota.to_document()]), encoding="utf-8")
            loaded = load_quota_snapshots([path])
            self.assertEqual(
                loaded[("proj-a", "us-central1")].metrics["HDB_TOTAL_GB"].limit,
                100.0,
            )
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(PreflightError):
                load_quota_snapshots([path])
        with self.assertRaises(PreflightError):
            parse_region_document({"quotas": []}, "test")

    def test_rejects_non_finite_and_negative_values(self) -> None:
        for limit, usage in (
            (float("nan"), 0.0),
            (float("inf"), 0.0),
            (81920.0, float("nan")),
            (81920.0, -50000.0),
            (-2.0, 0.0),
        ):
            with (
                self.subTest(limit=limit, usage=usage),
                self.assertRaises(PreflightError),
            ):
                parse_region_document(
                    region_document(("HDB_TOTAL_GB", limit, usage)), "test"
                )
        quota = parse_region_document(
            region_document(("HDB_TOTAL_GB", -1.0, 0.0)), "test"
        )
        self.assertEqual(quota.metrics["HDB_TOTAL_GB"].limit, -1.0)

    def test_snapshot_source_is_bounded(self) -> None:
        document = region_document(("HDB_TOTAL_GB", 100.0, 0.0))
        document["quotas"][0]["source"] = "evil\n" + "x" * 500
        quota = parse_region_document(document, "test")
        source = quota.metrics["HDB_TOTAL_GB"].source
        self.assertNotIn("\n", source)
        self.assertEqual(len(source), MAX_REPORT_TEXT_LENGTH + len("..."))


if __name__ == "__main__":
    unittest.main()
