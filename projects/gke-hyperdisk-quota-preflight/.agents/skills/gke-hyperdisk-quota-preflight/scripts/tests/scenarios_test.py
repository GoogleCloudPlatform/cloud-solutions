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

"""End-to-end tests of the scenario bundles and templates."""

import json
import pathlib
import tempfile
import unittest
from collections.abc import Mapping
from typing import Any

from preflight.cli import main
from preflight.inputs import load_manifests, load_plan_bundle
from preflight.models import EXIT_FAIL, EXIT_PASS
from preflight.outputs import REPORT_JSON_NAME
from preflight.plan import PlanOverrides, parse_plan
from preflight.yaml_safe import load_yaml_documents

from .helpers import (
    CUD_COMMENT,
    OFFLINE_SNAPSHOT,
    SCENARIO_DIR,
    SKILL_DIR,
    make_context,
    plan_dict,
    region_document,
    stateful_set,
)


@unittest.skipUnless(SCENARIO_DIR.is_dir(), "Terraform scenarios not found")
class ScenarioTest(unittest.TestCase):
    """End-to-end tests of the scenario bundles under terraform/scenarios."""

    def run_scenario(self, name: str) -> tuple[int, dict[str, Any]]:
        """Runs the CLI on a scenario and returns the exit code and report."""
        with tempfile.TemporaryDirectory() as temp_dir:
            exit_code = main(
                [
                    "--plan",
                    str(SCENARIO_DIR / name),
                    "--quota-snapshot-json",
                    str(OFFLINE_SNAPSHOT),
                    "--output-dir",
                    temp_dir,
                    "--log-level",
                    "ERROR",
                ]
            )
            report = json.loads(
                (pathlib.Path(temp_dir) / REPORT_JSON_NAME).read_text(
                    encoding="utf-8"
                )
            )
        return exit_code, report

    @staticmethod
    def rule_ids(report: Mapping[str, Any]) -> set[tuple[str, str]]:
        """Returns the rule ID and severity of every finding in a report."""
        return {
            (finding["ruleId"], finding["severity"])
            for validator in report["validators"]
            for finding in validator["findings"]
        }

    @staticmethod
    def capacity_check(report: Mapping[str, Any]) -> dict[str, Any]:
        """Returns the HDB_TOTAL_GB quota check of a report."""
        return next(
            check
            for check in report["quotaChecks"]
            if check["metric"] == "HDB_TOTAL_GB"
        )

    def test_offline_snapshots_report_zonal_quota_as_info(self) -> None:
        for name in (
            "pass-small-scaleout.yaml",
            "fail-80tib-breach.yaml",
            "fail-multi-project-breach.yaml",
        ):
            with self.subTest(name=name):
                _, report = self.run_scenario(name)
                # Offline snapshots carry no zonal limits, so the zonal rule
                # adds only INFO findings that leave the status unchanged.
                self.assertEqual(
                    {
                        (check["limit"], check["limitSource"])
                        for check in report["zonalQuotaChecks"]
                    },
                    {(None, "not reported")},
                )
                self.assertEqual(
                    {
                        severity
                        for rule_id, severity in self.rule_ids(report)
                        if rule_id == "HDB-ZONAL-PERFORMANCE-QUOTA"
                    },
                    {"INFO"},
                )

    def test_pass_small_scaleout(self) -> None:
        exit_code, report = self.run_scenario("pass-small-scaleout.yaml")
        self.assertEqual(exit_code, EXIT_PASS)
        self.assertEqual(report["overallStatus"], "PASS")
        check = self.capacity_check(report)
        # 3 nodes x 50 GB + 3 replicas x 50 GiB = 300 GB. With 20% headroom
        # and 4,096 GB in use in the offline snapshot, usage is 4,456 GB.
        self.assertEqual(
            (check["rawDemand"], check["requiredDemand"]), (300, 360)
        )
        self.assertEqual(check["projectedUsage"], 4456.0)

    def test_fail_80tib_breach(self) -> None:
        exit_code, report = self.run_scenario("fail-80tib-breach.yaml")
        self.assertEqual(exit_code, EXIT_FAIL)
        check = self.capacity_check(report)
        # 300 nodes x 200 GB worst-case rung + 20 x 1,024 GB = 80,480 GB.
        # 80,480 x 1.2 + 4,096 GB in use = 100,672 GB, which rounds up to
        # 99 x 1,024 = 101,376 GB.
        self.assertEqual(check["rawDemand"], 80480)
        self.assertEqual(check["projectedUsage"], 100672.0)
        self.assertIn(("HDB-CAPACITY-CEILING", "FAIL"), self.rule_ids(report))
        (request,) = report["quotaRequests"]
        self.assertEqual(request["preferredValue"], 101376)
        self.assertEqual(request["contactEmail"], "platform-team@example.com")

    def test_fail_multi_project_breach(self) -> None:
        exit_code, report = self.run_scenario("fail-multi-project-breach.yaml")
        self.assertEqual(exit_code, EXIT_FAIL)
        projected = {
            (check["projectId"], check["region"]): check["projectedUsage"]
            for check in report["quotaChecks"]
            if check["metric"] == "HDB_TOTAL_GB"
        }
        self.assertEqual(
            projected,
            {
                ("retail-east-project", "us-east4"): 92160.0,
                ("retail-eu-project", "europe-west4"): 108000.0,
                ("example-project", "us-central1"): 5296.0,
            },
        )
        # 92,160 GB is already a multiple of 1,024 GB, and 108,000 GB
        # rounds up to 106 x 1,024 = 108,544 GB.
        self.assertEqual(
            [
                (r["projectId"], r["region"], r["preferredValue"])
                for r in report["quotaRequests"]
            ],
            [
                ("retail-east-project", "us-east4", 92160),
                ("retail-eu-project", "europe-west4", 108544),
            ],
        )


class TemplateRulesTest(unittest.TestCase):
    """Tests that the YAML templates follow the ComputeClass template rules."""

    ASSETS_DIR = SKILL_DIR / "assets"

    def yaml_templates(self) -> list[pathlib.Path]:
        """Returns the YAML assets and scenario bundles."""
        paths = sorted(self.ASSETS_DIR.glob("*.yaml"))
        if SCENARIO_DIR.is_dir():
            paths.extend(sorted(SCENARIO_DIR.glob("*.yaml")))
        return paths

    def test_compute_class_templates_follow_yaml_rules(self) -> None:
        paths = self.yaml_templates()
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertIn("# EXAMPLE TEMPLATE - DO NOT DEPLOY", text)
                self.assertNotIn("bootDiskSizeGb", text)
                for line in text.splitlines():
                    if "machineFamily:" in line:
                        self.assertIn(CUD_COMMENT, line)
                for document in load_yaml_documents(text):
                    if document.get("kind") != "ComputeClass":
                        continue
                    for priority in document["spec"]["priorities"]:
                        self.assertIs(type(priority["minCores"]), int)
                        self.assertIs(type(priority["spot"]), bool)
                        storage = priority["storage"]
                        self.assertIs(type(storage["bootDiskSize"]), int)

    def test_diversified_template_sizes_the_worst_case(self) -> None:
        objects = load_manifests(
            [self.ASSETS_DIR / "diversified-computeclass-template.yaml"]
        )
        objects.append(
            stateful_set("db", "diversified-rwo", "100Gi", replicas=3)
        )
        context = make_context(
            objects,
            plan_dict([("diversified-stateful", 3)], [{"name": "db"}]),
            [region_document(("HDB_TOTAL_GB", 81920.0, 0.0))],
        )
        # The n4 rung sets the 100 GB Hyperdisk Balanced worst case although
        # the n2 rung uses pd-balanced, and the dynamic StorageClass sizes as
        # Hyperdisk Balanced: 3 x 100 GB + 3 x 100 GiB = 600 GB.
        boot_basis = (
            "3 nodes x 100 GB hyperdisk-balanced boot disk (worst case: rung "
            "1, n4)"
        )
        volume_basis = (
            "3 x 100 GiB data volumes (StorageClass diversified-rwo: dynamic "
            "pd-balanced or hyperdisk-balanced)"
        )
        self.assertEqual(
            [
                (line.basis, line.demand.capacity_gb)
                for line in context.demand_lines
            ],
            [(boot_basis, 300), (volume_basis, 300)],
        )

    def test_plan_template_asset_parses(self) -> None:
        path = self.ASSETS_DIR / "scaleout-plan-template.yaml"
        raw_plan, manifests = load_plan_bundle(path)
        plan = parse_plan(raw_plan, PlanOverrides())
        self.assertEqual(plan.headroom_percent, 20)
        self.assertEqual(manifests, [])


if __name__ == "__main__":
    unittest.main()
