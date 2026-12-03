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

"""Tests of the command-line interface."""

import argparse
import csv
import io
import json
import logging
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from preflight import inputs
from preflight.cli import PrintableFormatter, main, positive_int
from preflight.models import EXIT_ERROR, EXIT_PASS, HDB
from preflight.outputs import (
    QIR_CSV_NAME,
    QIR_SCRIPT_NAME,
    QUOTA_SNAPSHOT_NAME,
    REPORT_JSON_NAME,
    REPORT_MARKDOWN_NAME,
)

from .helpers import (
    ZONES,
    FakeRunner,
    cloud_quota_infos,
    compute_class,
    limit_entry,
    plan_dict,
    region_document,
    rung,
    storage_class,
)
from .yaml_fixtures import dump_yaml, dump_yaml_documents


class MainTest(unittest.TestCase):
    """Tests of the main entry point and its exit codes."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp_dir.name)
        self.plan = self.root / "plan.yaml"
        self.plan.write_text(
            dump_yaml_documents(
                [
                    {"scaleOutPlan": plan_dict([("cc", 2)])},
                    compute_class("cc", rung("n4", HDB, 50)),
                ]
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_total_input_limit_counts_plan_and_snapshots(self) -> None:
        snapshot = self.root / "snapshot.json"
        snapshot.write_text(
            json.dumps([region_document(("HDB_TOTAL_GB", 81920.0, 0.0))]),
            encoding="utf-8",
        )
        args = [
            "--plan",
            str(self.plan),
            "--quota-snapshot-json",
            str(snapshot),
            "--output-dir",
            str(self.root / "out"),
        ]
        with mock.patch.object(
            inputs, "MAX_TOTAL_INPUT_BYTES", self.plan.stat().st_size
        ):
            self.assertEqual(main(args), 2)
        self.assertEqual(main(args), 0)

    def test_multi_project_plan_writes_one_request_per_region(self) -> None:
        plan = {
            "scaleOutPlan": {
                "name": "multi-project",
                "contactEmail": "team@example.com",
                "clusters": [
                    {
                        "name": "east",
                        "projectId": "proj-alpha",
                        "region": "us-east4",
                        "computeClasses": [{"name": "cc", "targetNodes": 700}],
                    },
                    {
                        "name": "central",
                        "projectId": "proj-beta",
                        "region": "us-central1",
                        "computeClasses": [{"name": "cc", "targetNodes": 900}],
                    },
                    {
                        "name": "small",
                        "projectId": "proj-gamma",
                        "region": "europe-west4",
                        "computeClasses": [{"name": "cc", "targetNodes": 2}],
                    },
                ],
            }
        }
        self.plan.write_text(
            dump_yaml_documents(
                [plan, compute_class("cc", rung("n4", HDB, 100))]
            ),
            encoding="utf-8",
        )
        snapshot = self.root / "snapshot.json"
        snapshot.write_text(
            json.dumps(
                [
                    {
                        "name": region,
                        "quotas": [
                            {"metric": "HDB_TOTAL_GB", "limit": 81920.0}
                        ],
                    }
                    for region in ("us-east4", "us-central1", "europe-west4")
                ]
            ),
            encoding="utf-8",
        )
        output_dir = self.root / "out"
        exit_code = main(
            [
                "--plan",
                str(self.plan),
                "--quota-snapshot-json",
                str(snapshot),
                "--output-dir",
                str(output_dir),
            ]
        )
        self.assertEqual(exit_code, 1)
        with (output_dir / QIR_CSV_NAME).open(encoding="utf-8") as stream:
            rows = [
                (row["project_id"], row["region"], row["preferred_value"])
                for row in csv.DictReader(stream)
                if row["quota_id"].startswith("HDB-TOTAL-GB")
            ]
        # 700 and 900 nodes x 100 GB x 1.2 = 84,000 and 108,000 GB, which
        # round up to 1,024 GB multiples. proj-gamma needs no request.
        self.assertEqual(
            rows,
            [
                ("proj-alpha", "us-east4", "84992"),
                ("proj-beta", "us-central1", "108544"),
            ],
        )
        script = (output_dir / QIR_SCRIPT_NAME).read_text(encoding="utf-8")
        self.assertNotIn("proj-gamma", script)
        self.assertNotIn("CLOUDSDK_", script)
        report = json.loads(
            (output_dir / REPORT_JSON_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(
            [
                (t["projectId"], t["region"], t["provisionedGib"])
                for t in report["provisionedTotals"]
            ],
            [
                ("proj-alpha", "us-east4", 70000),
                ("proj-beta", "us-central1", 90000),
                ("proj-gamma", "europe-west4", 200),
            ],
        )

    def test_live_mode_uses_runner_and_saves_snapshot(self) -> None:
        disk = {
            "type": HDB,
            "zone": "us-central1-b",
            "sizeGb": "10",
            "provisionedIops": "3500",
            "provisionedThroughput": "140",
        }
        runner = FakeRunner(
            {
                "compute regions": region_document(
                    ("HDB_TOTAL_GB", 81920.0, 0.0)
                ),
                "quotas info": cloud_quota_infos(limit_entry("1000", ZONES)),
                "compute disks": [disk],
            }
        )
        output_dir = self.root / "out"
        exit_code = main(
            [
                "--plan",
                str(self.plan),
                "--live",
                "--project-id",
                "live-project",
                "--output-dir",
                str(output_dir),
                "--log-level",
                "ERROR",
            ],
            runner=runner,
        )
        # The zonal WARN finding does not fail the run.
        self.assertEqual(exit_code, EXIT_PASS)
        self.assertIn("--project=live-project", runner.calls[0])
        snapshot = json.loads((output_dir / QUOTA_SNAPSHOT_NAME).read_text())
        self.assertEqual(snapshot[0]["project"], "live-project")
        # Snapshots follow the regions describe format without zonal quota.
        self.assertEqual(set(snapshot[0]), {"region", "project", "quotas"})
        report = json.loads(
            (output_dir / REPORT_JSON_NAME).read_text(encoding="utf-8")
        )
        self.assertEqual(report["overallStatus"], "WARN")
        self.assertEqual(report["quotaRequests"], [])
        # 2 nodes x (3,300 - 3,000) IOPS = 600 IOPS, or 720 IOPS with 20%
        # headroom, on top of the 500 IOPS above baseline in us-central1-b.
        self.assertEqual(
            report["zonalQuotaChecks"][0],
            {
                "projectId": "live-project",
                "region": "us-central1",
                "metric": "HDB_TOTAL_IOPS",
                "quotaId": "HDB-TOTAL-IOPS-per-project-zone",
                "unit": "IOPS",
                "limit": 1000.0,
                "limitSource": "cloud quotas default",
                "usage": 500.0,
                "rawDemand": 600,
                "requiredDemand": 720,
                "projectedUsage": 1220.0,
                "utilizationPercent": 122.0,
                "exceedsLimit": True,
                "zones": list(ZONES),
                "usageZone": "us-central1-b",
            },
        )
        self.assertEqual(
            [
                (f["ruleId"], f["severity"])
                for f in report["validators"][0]["findings"]
                if f["ruleId"].endswith("PERFORMANCE-QUOTA")
            ],
            [
                ("HDB-PERFORMANCE-QUOTA", "PASS"),
                ("HDB-PERFORMANCE-QUOTA", "PASS"),
                ("HDB-ZONAL-PERFORMANCE-QUOTA", "WARN"),
                ("HDB-ZONAL-PERFORMANCE-QUOTA", "PASS"),
            ],
        )
        markdown = (output_dir / REPORT_MARKDOWN_NAME).read_text()
        self.assertIn(
            "| `live-project` | `us-central1` | `HDB_TOTAL_IOPS` (IOPS) | "
            "1,000 (cloud quotas default) | 500 (us-central1-b) | 600 | 720 | "
            "1,220 | 122% | EXCEEDS LIMIT |",
            markdown,
        )

    def test_plan_manifests_replace_discovered_manifests(self) -> None:
        discovered = self.root / "discovered.yaml"
        discovered.write_text(
            dump_yaml(
                {
                    "apiVersion": "v1",
                    "kind": "List",
                    "items": [compute_class("cc", rung("n4", HDB, 500))],
                }
            ),
            encoding="utf-8",
        )
        snapshot = self.root / "snapshot.json"
        snapshot.write_text(
            json.dumps(region_document(("HDB_TOTAL_GB", 81920.0, 0.0))),
            encoding="utf-8",
        )
        output_dir = self.root / "out"
        exit_code = main(
            [
                "--plan",
                str(self.plan),
                "--manifests",
                str(discovered),
                "--quota-snapshot-json",
                str(snapshot),
                "--output-dir",
                str(output_dir),
                "--log-level",
                "ERROR",
            ]
        )
        self.assertEqual(exit_code, EXIT_PASS)
        report = json.loads(
            (output_dir / REPORT_JSON_NAME).read_text(encoding="utf-8")
        )
        check = next(
            check
            for check in report["quotaChecks"]
            if check["metric"] == "HDB_TOTAL_GB"
        )
        # Two nodes with the embedded 50 GB boot disk, not the discovered
        # 500 GB boot disk.
        self.assertEqual(check["rawDemand"], 100)

    def test_input_errors_return_exit_code_two(self) -> None:
        exit_code = main(
            [
                "--plan",
                str(self.root / "missing.yaml"),
                "--quota-snapshot-json",
                str(self.root / "missing.json"),
                "--log-level",
                "ERROR",
            ]
        )
        self.assertEqual(exit_code, EXIT_ERROR)

    def test_numbers_beyond_64_bits_return_exit_code_two(self) -> None:
        # Without the bound, the float arithmetic of the quota checks raised
        # an OverflowError, and the traceback exited with the FAIL code 1.
        plan = self.root / "plan.json"
        plan.write_text(
            json.dumps({"scaleOutPlan": plan_dict([("cc", 10**30)])}),
            encoding="utf-8",
        )
        with self.assertLogs("preflight.cli", logging.ERROR) as logs:
            exit_code = main(
                [
                    "--plan",
                    str(plan),
                    "--quota-snapshot-json",
                    str(self.root / "missing.json"),
                ]
            )
        self.assertEqual(exit_code, EXIT_ERROR)
        self.assertEqual(
            logs.output,
            [
                (
                    "ERROR:preflight.cli:scaleOutPlan.clusters[0]"
                    ".computeClasses[0].targetNodes must be at most "
                    "9,223,372,036,854,775,807."
                )
            ],
        )

    def test_non_utf8_manifest_returns_exit_code_two(self) -> None:
        manifest = self.root / "utf16.yaml"
        manifest.write_text(dump_yaml(storage_class("sc")), encoding="utf-16")
        snapshot = self.root / "snapshot.json"
        snapshot.write_text(
            json.dumps(region_document(("HDB_TOTAL_GB", 81920.0, 0.0))),
            encoding="utf-8",
        )
        exit_code = main(
            [
                "--plan",
                str(self.plan),
                "--manifests",
                str(manifest),
                "--quota-snapshot-json",
                str(snapshot),
                "--output-dir",
                str(self.root / "out"),
                "--log-level",
                "ERROR",
            ]
        )
        self.assertEqual(exit_code, EXIT_ERROR)

    def test_argument_validation(self) -> None:
        invalid = [
            ["--plan", str(self.plan)],
            ["--plan", str(self.plan), "--live", "--quota-snapshot-json", "a"],
            ["--plan", str(self.plan), "--live", "--assumed-hdb-limit-gb", "0"],
        ]
        for argv in invalid:
            with (
                self.subTest(argv=argv),
                mock.patch("sys.stderr", new_callable=io.StringIO),
                self.assertRaises(SystemExit),
            ):
                main(argv)


class PositiveIntTest(unittest.TestCase):
    """Tests of the positive_int argument type."""

    def test_valid_and_invalid_values(self) -> None:
        self.assertEqual(positive_int("2048"), 2048)
        for value, message in (
            ("abc", "'abc' is not an integer"),
            ("1.5", "'1.5' is not an integer"),
            ("0", "'0' must be positive"),
            (
                "9223372036854775808",
                (
                    "'9223372036854775808' must be at most "
                    "9,223,372,036,854,775,807"
                ),
            ),
        ):
            with (
                self.subTest(value=value),
                self.assertRaises(argparse.ArgumentTypeError) as caught,
            ):
                positive_int(value)
            self.assertEqual(str(caught.exception), message)


class PrintableFormatterTest(unittest.TestCase):
    """Tests of the log formatter that main installs."""

    def test_escapes_terminal_control_sequences(self) -> None:
        record = logging.LogRecord(
            "preflight.cli",
            logging.ERROR,
            __file__,
            1,
            "%s does not exist.",
            ("/tmp/plan\x1b[2J\r.yaml",),
            None,
        )
        formatter = PrintableFormatter("%(levelname)s: %(message)s")
        self.assertEqual(
            formatter.format(record),
            "ERROR: /tmp/plan\\x1b[2J\\r.yaml does not exist.",
        )

    def test_newlines_cannot_forge_log_lines(self) -> None:
        record = logging.LogRecord(
            "preflight.cli",
            logging.ERROR,
            __file__,
            1,
            "Cannot parse %s.",
            ("/tmp/x\nERROR: forged.yaml",),
            None,
        )
        formatter = PrintableFormatter("%(levelname)s: %(message)s")
        self.assertEqual(
            formatter.format(record),
            "ERROR: Cannot parse /tmp/x\\nERROR: forged.yaml.",
        )
        # A traceback keeps its own line breaks.
        try:
            raise ValueError("boom")
        except ValueError:
            record.exc_info = sys.exc_info()
        lines = formatter.format(record).splitlines()
        self.assertEqual(
            lines[0], "ERROR: Cannot parse /tmp/x\\nERROR: forged.yaml."
        )
        self.assertEqual(lines[1], "Traceback (most recent call last):")


if __name__ == "__main__":
    unittest.main()
