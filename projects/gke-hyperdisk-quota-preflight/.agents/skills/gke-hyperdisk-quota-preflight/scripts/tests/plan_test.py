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

"""Tests of scale-out plan parsing."""

import unittest

from preflight.models import PreflightError
from preflight.plan import PlanOverrides, parse_plan

from .helpers import plan_dict


class PlanParsingTest(unittest.TestCase):
    """Tests of scale-out plan parsing and validation."""

    def test_overrides_take_precedence(self) -> None:
        plan = parse_plan(
            plan_dict([("cc", 3)], contactEmail="team@example.com"),
            PlanOverrides(
                project_id="other-project",
                region="europe-west4",
                headroom_percent=10,
                contact_email="ops@example.com",
            ),
        )
        self.assertEqual(plan.headroom_percent, 10)
        self.assertEqual(plan.contact_email, "ops@example.com")
        self.assertEqual(
            plan.project_regions(), [("other-project", "europe-west4")]
        )

    def test_headroom_override_must_be_finite_and_in_range(self) -> None:
        for value in (float("nan"), float("inf"), -0.5, 500.5):
            with (
                self.subTest(value=value),
                self.assertRaises(PreflightError) as caught,
            ):
                parse_plan(
                    plan_dict([("cc", 1)]),
                    PlanOverrides(headroom_percent=value),
                )
            self.assertEqual(
                str(caught.exception),
                "The safety headroom must be between 0 and 500 percent.",
            )

    def test_repeated_targets_raise(self) -> None:
        repeated_class = plan_dict([("cc", 10), ("cc", 10)])
        repeated_set = plan_dict(
            stateful_sets=[
                {"name": "db"},
                {"name": "db", "namespace": "default"},
            ]
        )
        for raw, target in (
            (repeated_class, "ComputeClass cc"),
            (repeated_set, "StatefulSet default/db"),
        ):
            with (
                self.subTest(target=target),
                self.assertRaises(PreflightError) as caught,
            ):
                parse_plan(raw, PlanOverrides())
            self.assertEqual(
                str(caught.exception),
                f"scaleOutPlan.clusters[0] lists {target} more than once. "
                "List each target once with its peak count.",
            )
        # The same name in different namespaces is a different target.
        plan = parse_plan(
            plan_dict(
                stateful_sets=[
                    {"name": "db", "namespace": "a"},
                    {"name": "db", "namespace": "b"},
                ]
            ),
            PlanOverrides(),
        )
        self.assertEqual(len(plan.clusters[0].workloads), 2)

    def test_workload_targets(self) -> None:
        plan = parse_plan(
            plan_dict(stateful_sets=[{"name": "db", "targetReplicas": 4}]),
            PlanOverrides(),
        )
        target = plan.clusters[0].workloads[0]
        self.assertEqual(target.key, ("StatefulSet", "default", "db"))
        self.assertEqual(target.target_replicas, 4)

    def test_entries_without_names_raise(self) -> None:
        cases = {
            "scaleOutPlan.clusters[0].computeClasses[0].name": plan_dict(
                [("", 1)]
            ),
            "scaleOutPlan.clusters[0].statefulSets[0].name": plan_dict(
                stateful_sets=[{"targetReplicas": 1}]
            ),
        }
        for field, raw in cases.items():
            with (
                self.subTest(field=field),
                self.assertRaises(PreflightError) as caught,
            ):
                parse_plan(raw, PlanOverrides())
            self.assertEqual(str(caught.exception), f"Set {field}.")

    def test_invalid_plans_raise(self) -> None:
        cases = {
            "project": plan_dict([("cc", 1)], projectId="Bad_Project"),
            "region": plan_dict([("cc", 1)], region="moon"),
            "clusters": plan_dict(clusters=[]),
            "quoted nodes": plan_dict([("cc", "3")]),
            "email": plan_dict([("cc", 1)], contactEmail="not-an-email"),
            "headroom": plan_dict([("cc", 1)], headroomPercent=900),
            "negative headroom": plan_dict([("cc", 1)], headroomPercent=-1),
            "nan headroom": plan_dict(
                [("cc", 1)], headroomPercent=float("nan")
            ),
            "infinite headroom": plan_dict(
                [("cc", 1)], headroomPercent=float("inf")
            ),
            "empty cluster": plan_dict(),
        }
        for name, raw in cases.items():
            with (
                self.subTest(case=name),
                self.assertRaises(PreflightError),
            ):
                parse_plan(raw, PlanOverrides())
        raw = plan_dict([("cc", 1)])
        raw["clusters"][0]["persistentVolumeClaims"] = [
            {"name": "pvc", "targetReplicas": 2}
        ]
        with self.assertRaises(PreflightError):
            parse_plan(raw, PlanOverrides())
        # Command-line overrides are not stripped, so a trailing newline must
        # fail validation.
        for overrides in (
            PlanOverrides(project_id="example-project\n"),
            PlanOverrides(region="us-central1\n"),
            PlanOverrides(contact_email="team@example.com\n"),
        ):
            with (
                self.subTest(overrides=overrides),
                self.assertRaises(PreflightError),
            ):
                parse_plan(plan_dict([("cc", 1)]), overrides)


if __name__ == "__main__":
    unittest.main()
