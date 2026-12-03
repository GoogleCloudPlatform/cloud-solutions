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

"""Tests for the JSON and Markdown assessment reports."""

import unittest

from preflight.models import HDB, TOOL_VERSION
from preflight.quotas import ZonalQuota
from preflight.registry import (
    PreflightContext,
    ValidatorOutcome,
    run_validators,
)
from preflight.reports import (
    build_report,
    markdown_table,
    quota_table,
    render_markdown_report,
)
from preflight.validators import VALIDATORS

from .helpers import (
    compute_class,
    make_context,
    plan_dict,
    region_document,
    rung,
)

TEMPLATE = "$plan_name $overall_status\n$quota_request_table\n$assumptions"


def context_with_limit(gb_limit: float) -> PreflightContext:
    """Returns a context of ten n4 nodes with 100 GB boot disks.

    The snapshot reports the capacity quota with 100 GB in use and omits the
    IOPS quota.
    """
    return make_context(
        [compute_class("cc", rung("n4", HDB, 100))],
        plan_dict([("cc", 10)], headroomPercent=0),
        [
            region_document(
                ("HDB_TOTAL_GB", gb_limit, 100.0),
                ("HDB_TOTAL_THROUGHPUT", 100000.0, 0.0),
            )
        ],
    )


def outcomes_of(context: PreflightContext) -> list[ValidatorOutcome]:
    """Runs every registered validator on a context."""
    return run_validators(context, VALIDATORS)


class MarkdownTableTest(unittest.TestCase):
    """Tests the Markdown table renderer."""

    def test_cells_escape_pipes_and_join_lines(self) -> None:
        self.assertEqual(
            markdown_table(("A", "B"), [("x|y", "one\ntwo  three"), (1, 2)]),
            "| A | B |\n| --- | --- |\n| x\\|y | one two three |\n| 1 | 2 |",
        )

    def test_table_without_rows_keeps_headers(self) -> None:
        self.assertEqual(markdown_table(("A",), []), "| A |\n| --- |")


class ReportTest(unittest.TestCase):
    """Tests the report contents against the expected sizing values."""

    def test_json_report_values(self) -> None:
        context = context_with_limit(500.0)
        report = build_report(context, outcomes_of(context))
        self.assertEqual(report["tool"], "hyperdisk_preflight")
        self.assertEqual(report["toolVersion"], TOOL_VERSION)
        self.assertEqual(report["overallStatus"], "FAIL")
        self.assertEqual(report["quotaSource"], "snapshot")
        # 100 GB boot disks provision 3,600 IOPS and 290 MiB/s each.
        self.assertEqual(
            report["provisionedTotals"],
            [
                {
                    "projectId": "example-project",
                    "region": "us-central1",
                    "provisionedGib": 1000,
                    "provisionedIops": 36000,
                    "provisionedThroughputMibps": 2900,
                }
            ],
        )
        # Without headroom, 1,000 GB + 100 GB in use = 1,100 GB, which
        # rounds up to 2 x 1,024 = 2,048 GB.
        self.assertEqual(
            [
                (request["quotaId"], request["preferredValue"])
                for request in report["quotaRequests"]
            ],
            [("HDB-TOTAL-GB-per-project-region", 2048)],
        )
        (validator,) = report["validators"]
        self.assertEqual(
            list(validator), ["name", "title", "status", "findings"]
        )
        self.assertEqual(
            (validator["name"], validator["title"], validator["status"]),
            (
                "check_regional_hyperdisk_80tib_ceiling",
                (
                    "Regional Hyperdisk Balanced quota ceiling "
                    "(80 TiB common limit)"
                ),
                "FAIL",
            ),
        )

    def test_quota_table_statuses(self) -> None:
        rows = {
            row.split(" | ")[2]: row.split(" | ")[-1].rstrip(" |")
            for row in quota_table(
                context_with_limit(500.0).quota_checks
            ).splitlines()[2:]
        }
        self.assertEqual(
            rows,
            {
                "`HDB_TOTAL_GB` (GB)": "EXCEEDS LIMIT",
                "`HDB_TOTAL_IOPS` (IOPS)": "NOT REPORTED",
                "`HDB_TOTAL_THROUGHPUT` (MiB/s)": "WITHIN LIMIT",
            },
        )

    def test_offline_zonal_checks_are_not_reported(self) -> None:
        context = context_with_limit(81920.0)
        report = build_report(context, outcomes_of(context))
        # Without headroom, 10 nodes x 600 IOPS = 6,000 IOPS and
        # 10 x 150 MiB/s = 1,500 MiB/s.
        self.assertEqual(
            report["zonalQuotaChecks"],
            [
                {
                    "projectId": "example-project",
                    "region": "us-central1",
                    "metric": metric,
                    "quotaId": quota_id,
                    "unit": unit,
                    "limit": None,
                    "limitSource": "not reported",
                    "usage": 0.0,
                    "rawDemand": demand,
                    "requiredDemand": demand,
                    "projectedUsage": float(demand),
                    "utilizationPercent": None,
                    "exceedsLimit": False,
                    "zones": [],
                    "usageZone": "",
                }
                for metric, quota_id, unit, demand in (
                    (
                        "HDB_TOTAL_IOPS",
                        "HDB-TOTAL-IOPS-per-project-zone",
                        "IOPS",
                        6000,
                    ),
                    (
                        "HDB_TOTAL_THROUGHPUT",
                        "HDB-TOTAL-THROUGHPUT-per-project-zone",
                        "MiB/s",
                        1500,
                    ),
                )
            ],
        )
        self.assertEqual(
            render_markdown_report(
                context, outcomes_of(context), "$zonal_quota_table"
            ).splitlines()[2:],
            [
                (
                    "| `example-project` | `us-central1` | `HDB_TOTAL_IOPS` "
                    "(IOPS) | not reported (not reported) | 0 | 6,000 | "
                    "6,000 | 6,000 | n/a | NOT REPORTED |"
                ),
                (
                    "| `example-project` | `us-central1` | "
                    "`HDB_TOTAL_THROUGHPUT` (MiB/s) | not reported (not "
                    "reported) | 0 | 1,500 | 1,500 | 1,500 | n/a | "
                    "NOT REPORTED |"
                ),
            ],
        )

    def test_zonal_usage_names_the_busiest_zone(self) -> None:
        context = make_context(
            [compute_class("cc", rung("n4", HDB, 100))],
            plan_dict([("cc", 10)], headroomPercent=0),
            [region_document(("HDB_TOTAL_GB", 81920.0, 0.0))],
            zonal={
                "HDB_TOTAL_IOPS": ZonalQuota(
                    6000000.0,
                    "cloud quotas default",
                    ("us-central1-a", "us-central1-b"),
                    5000.0,
                    "us-central1-b",
                ),
                "HDB_TOTAL_THROUGHPUT": ZonalQuota(
                    -1.0, "cloud quotas default", (), 0.0, ""
                ),
            },
        )
        # 5,000 IOPS in use plus 10 nodes x 600 IOPS = 11,000 IOPS. Without
        # usage, the cell shows no zone.
        self.assertEqual(
            quota_table(context.zonal_checks).splitlines()[2:],
            [
                (
                    "| `example-project` | `us-central1` | `HDB_TOTAL_IOPS` "
                    "(IOPS) | 6,000,000 (cloud quotas default) | 5,000 "
                    "(us-central1-b) | 6,000 | 6,000 | 11,000 | 0.2% | "
                    "WITHIN LIMIT |"
                ),
                (
                    "| `example-project` | `us-central1` | "
                    "`HDB_TOTAL_THROUGHPUT` (MiB/s) | unlimited (cloud quotas "
                    "default) | 0 | 1,500 | 1,500 | 1,500 | n/a | WITHIN "
                    "LIMIT |"
                ),
            ],
        )

    def test_markdown_report_omits_template_comments(self) -> None:
        context = context_with_limit(81920.0)
        template = (
            "# Title\n\n<!--\n  Note.\n-->\n<!-- markdownlint-disable MD029 "
            "-->\n\n## $plan_name\n"
        )
        self.assertEqual(
            render_markdown_report(context, outcomes_of(context), template),
            "# Title\n\n## test-plan\n",
        )

    def test_markdown_report_without_requests(self) -> None:
        context = context_with_limit(81920.0)
        self.assertEqual(
            render_markdown_report(context, outcomes_of(context), TEMPLATE),
            "test-plan PASS\nThe plan needs no quota increase requests.\n"
            "- None.",
        )

    def test_markdown_report_lists_requests(self) -> None:
        context = context_with_limit(500.0)
        report = render_markdown_report(context, outcomes_of(context), TEMPLATE)
        self.assertTrue(report.startswith("test-plan FAIL\n| Project |"))
        self.assertIn(
            "| `example-project` | `us-central1` | "
            "`HDB-TOTAL-GB-per-project-region` | 500 | 2,048 GB |",
            report,
        )


if __name__ == "__main__":
    unittest.main()
