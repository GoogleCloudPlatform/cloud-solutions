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

"""Tests of the regional Hyperdisk Balanced capacity validator."""

import unittest

from preflight.models import (
    CAPACITY,
    DEFAULT_HDB_CEILING_GB,
    HDB,
    IOPS,
    PD_BALANCED,
    QUOTA_METRICS,
    Finding,
    QuotaRequest,
    Severity,
)
from preflight.quotas import ZonalQuota
from preflight.registry import PreflightContext

from .helpers import (
    compute_class,
    findings_of,
    make_context,
    plan_dict,
    region_document,
    run_one,
    rung,
    stateful_set,
    storage_class,
)


class CapacityValidatorTest(unittest.TestCase):
    """Tests of the check_regional_hyperdisk_80tib_ceiling validator."""

    NAME = "check_regional_hyperdisk_80tib_ceiling"

    def context(
        self, nodes: int, *quotas: tuple[str, float, float]
    ) -> PreflightContext:
        """Returns context for n4 ComputeClass nodes with 100 GB boot disks."""
        return make_context(
            [compute_class("cc", rung("n4", HDB, 100))],
            plan_dict([("cc", nodes)]),
            [region_document(*quotas)],
        )

    def test_pass_within_limit(self) -> None:
        outcome = run_one(
            self.context(3, ("HDB_TOTAL_GB", 81920.0, 0.0)), self.NAME
        )
        self.assertIn(("HDB-CAPACITY-CEILING", "PASS"), findings_of(outcome))
        self.assertEqual(outcome.status, Severity.PASS)
        self.assertEqual(outcome.result.quota_requests, [])

    def test_fail_creates_rounded_quota_request(self) -> None:
        context = self.context(6, ("HDB_TOTAL_GB", 1000.0, 500.0))
        check = context.quota_checks[0]
        # 6 x 100 GB x 1.2 headroom = 720 GB. With 500 GB in use, 1,220 GB
        # rounds up to 2 x 1,024 = 2,048 GB.
        self.assertEqual((check.raw_demand, check.required), (600, 720))
        self.assertEqual(check.projected_usage, 1220.0)
        outcome = run_one(context, self.NAME)
        self.assertIn(("HDB-CAPACITY-CEILING", "FAIL"), findings_of(outcome))
        (request,) = outcome.result.quota_requests
        self.assertEqual(request.preferred_value, 2048)
        self.assertEqual(
            request.preference_id, "hd-preflight-hdb-total-gb-us-central1"
        )

    def test_longest_preference_id_fits_the_limit(self) -> None:
        # User-specified Google Cloud resource IDs, including Cloud Quotas
        # preference IDs, have at most 63 characters (AIP-122). These are the
        # longest region names.
        regions = (
            "europe-southwest1",
            "northamerica-northeast1",
            "southamerica-west1",
        )
        longest = max(
            (
                QuotaRequest(
                    project_id="example-project",
                    region=region,
                    metric=metric,
                    current_limit=0.0,
                    current_usage=0.0,
                    projected_usage=0,
                    preferred_value=0,
                    justification="",
                ).preference_id
                for metric in QUOTA_METRICS
                for region in regions
            ),
            key=len,
        )
        self.assertEqual(
            longest, "hd-preflight-hdb-total-throughput-northamerica-northeast1"
        )
        self.assertEqual(len(longest), 57)
        self.assertLessEqual(len(longest), 63)

    def volume_context(
        self, replicas: int, size: str, usage: float = 0.0
    ) -> PreflightContext:
        """Returns a context for a StatefulSet with no safety headroom."""
        return make_context(
            [
                storage_class("hdb", type="hyperdisk-balanced"),
                stateful_set("db", "hdb", size, replicas=replicas),
            ],
            plan_dict(
                stateful_sets=[{"name": "db", "namespace": "default"}],
                headroomPercent=0,
            ),
            [region_document(("HDB_TOTAL_GB", 81920.0, usage))],
        )

    def test_binary_80tib_ceiling(self) -> None:
        self.assertEqual(DEFAULT_HDB_CEILING_GB, 81920)
        for replicas, size, raw, status in (
            (80, "1Ti", 81920, "PASS"),
            (81, "1Ti", 82944, "FAIL"),
            # 1T is 10^12 bytes, which rounds up to 932 GiB.
            (80, "1T", 74560, "PASS"),
            (88, "1T", 82016, "FAIL"),
        ):
            with self.subTest(replicas=replicas, size=size):
                context = self.volume_context(replicas, size)
                self.assertEqual(context.quota_checks[0].raw_demand, raw)
                self.assertIn(
                    ("HDB-CAPACITY-CEILING", status),
                    findings_of(run_one(context, self.NAME)),
                )

    def test_current_usage_adds_to_scale_out_demand(self) -> None:
        context = self.volume_context(25, "1Ti", usage=61440.0)
        check = context.quota_checks[0]
        if check.limit is None:
            self.fail("the snapshot reports the capacity limit")
        self.assertLess(check.required, check.limit)
        # 25 x 1,024 GB + 61,440 GB in use = 87,040 GB > 81,920 GB.
        self.assertEqual(check.projected_usage, 87040.0)
        self.assertIn(
            ("HDB-CAPACITY-CEILING", "FAIL"),
            findings_of(run_one(context, self.NAME)),
        )

    def test_worst_case_rung_is_not_summed(self) -> None:
        context = make_context(
            [
                compute_class(
                    "cc",
                    rung("c4", HDB, 100),
                    rung("n4", HDB, 100),
                    rung("n2", PD_BALANCED, 500),
                )
            ],
            plan_dict([("cc", 300)], headroomPercent=0),
            [region_document(("HDB_TOTAL_GB", 81920.0, 0.0))],
        )
        checks = {check.metric.key: check for check in context.quota_checks}
        self.assertEqual(checks[CAPACITY.key].raw_demand, 30000)
        # 300 default 100 GiB volumes provision 3,600 IOPS each. Only the 600
        # IOPS above the free 3,000 IOPS baseline count against quota.
        self.assertEqual(checks[IOPS.key].raw_demand, 180000)
        legacy = make_context(
            [compute_class("legacy", rung("n2"))],
            plan_dict([("legacy", 300)]),
            [region_document(("HDB_TOTAL_GB", 81920.0, 0.0))],
        )
        self.assertEqual(legacy.quota_checks[0].raw_demand, 0)

    def test_volume_attributes_class_sets_performance(self) -> None:
        attributes_class = {
            "apiVersion": "storage.k8s.io/v1",
            "kind": "VolumeAttributesClass",
            "metadata": {"name": "gold"},
            "driverName": "pd.csi.storage.gke.io",
            "parameters": {"iops": "10000", "throughput": "500Mi"},
        }
        workload = stateful_set("db", "hdb", "100Gi", replicas=10)
        claim_spec = workload["spec"]["volumeClaimTemplates"][0]["spec"]
        claim_spec["volumeAttributesClassName"] = "gold"
        plan = plan_dict(
            stateful_sets=[{"name": "db", "namespace": "default"}],
            headroomPercent=0,
        )
        quota = [region_document(("HDB_TOTAL_GB", 81920.0, 0.0))]
        objects = [storage_class("hdb", type="hyperdisk-balanced"), workload]
        context = make_context(objects + [attributes_class], plan, quota)
        line = context.demand_lines[0]
        # 10 volumes x (10,000 - 3,000) = 70,000 IOPS and
        # 10 x (500 - 140) = 3,600 MiB/s.
        self.assertEqual(
            (line.demand.iops, line.demand.throughput_mibps), (70000, 3600)
        )
        self.assertIn("VolumeAttributesClass gold", line.basis)
        missing = make_context(objects, plan, quota)
        # Without gold, 10 x (3,600 default - 3,000) = 6,000 IOPS.
        self.assertEqual(missing.demand_lines[0].demand.iops, 6000)
        self.assertTrue(
            any(
                "VolumeAttributesClass gold is missing" in note.message
                for note in missing.assumptions
            )
        )

    def test_zero_utilization_reports_zero_percent(self) -> None:
        # Persistent Disk-only rungs add no Hyperdisk Balanced demand, so the
        # projected usage is 0% of a finite limit, which a falsy check hid.
        context = make_context(
            [compute_class("legacy", rung("n2"))],
            plan_dict([("legacy", 300)]),
            [
                region_document(
                    ("HDB_TOTAL_GB", 81920.0, 0.0),
                    ("HDB_TOTAL_IOPS", 160000.0, 0.0),
                )
            ],
            zonal={
                "HDB_TOTAL_IOPS": ZonalQuota(
                    6000000.0, "cloud quotas default", (), 0.0, ""
                )
            },
        )
        messages = [
            f.message
            for f in run_one(context, self.NAME).result.findings
            if f.severity == Severity.PASS
        ]
        self.assertEqual(
            messages,
            [
                (
                    "Projected HDB_TOTAL_GB usage is 0 GB: 0 GB in use plus 0 "
                    "GB of worst-case demand and 0 GB of 20% safety headroom, "
                    "against a limit of 81,920 GB (0% of the limit)."
                ),
                (
                    "Projected HDB_TOTAL_IOPS usage is 0 IOPS: 0 IOPS in use "
                    "plus 0 IOPS of worst-case demand and 0 IOPS of 20% safety "
                    "headroom, against a limit of 160,000 IOPS (0% of the "
                    "limit)."
                ),
                (
                    "Worst-case projected HDB_TOTAL_IOPS usage in one zone is "
                    "0 IOPS: 0 IOPS in use in the busiest zone plus all 0 IOPS "
                    "of regional worst-case demand and 0 IOPS of 20% safety "
                    "headroom, against a zonal limit of 6,000,000 IOPS (cloud "
                    "quotas default, 0% of the limit)."
                ),
            ],
        )

    def test_missing_metric_assumes_default_ceiling(self) -> None:
        context = self.context(1, ("CPUS", 24.0, 0.0))
        self.assertEqual(context.quota_checks[0].limit, 81920.0)
        outcome = run_one(context, self.NAME)
        self.assertIn(("HDB-LIMIT-UNVERIFIED", "WARN"), findings_of(outcome))
        self.assertIn(("HDB-PERFORMANCE-QUOTA", "INFO"), findings_of(outcome))

    def test_unlimited_and_raised_limits(self) -> None:
        unlimited = run_one(
            self.context(1, ("HDB_TOTAL_GB", -1.0, 0.0)), self.NAME
        )
        self.assertEqual(unlimited.status, Severity.PASS)
        # 900 x 100 GB x 1.2 = 108,000 GB exceeds the common 80 TiB limit but
        # fits within the raised 200,000 GB limit.
        raised = run_one(
            self.context(900, ("HDB_TOTAL_GB", 200000.0, 0.0)), self.NAME
        )
        self.assertIn(
            ("HDB-DEFAULT-CEILING-EXCEEDED", "INFO"), findings_of(raised)
        )
        notice = next(
            f
            for f in raised.result.findings
            if f.rule_id == "HDB-DEFAULT-CEILING-EXCEEDED"
        )
        self.assertEqual(
            notice.message,
            "Projected usage exceeds the commonly observed 80 TiB (81,920 GB) "
            "regional limit. The current project has a higher limit.",
        )
        self.assertEqual(raised.status, Severity.PASS)

    def test_finite_iops_limit_breach(self) -> None:
        context = self.context(
            100,
            ("HDB_TOTAL_GB", 81920.0, 0.0),
            ("HDB_TOTAL_IOPS", 50000.0, 0.0),
            ("HDB_TOTAL_THROUGHPUT", -1.0, 0.0),
        )
        outcome = run_one(context, self.NAME)
        self.assertIn(("HDB-PERFORMANCE-QUOTA", "FAIL"), findings_of(outcome))
        (request,) = outcome.result.quota_requests
        self.assertEqual(
            request.metric.quota_id, "HDB-TOTAL-IOPS-per-project-region"
        )
        # 100 nodes x 600 IOPS x 1.2 headroom = 72,000 IOPS, which rounds
        # up to the next 10,000 IOPS increment.
        self.assertEqual(request.preferred_value, 80000)

    def test_unknown_storage_class_warns(self) -> None:
        context = make_context(
            [stateful_set("db", "typo-class", "10Gi")],
            plan_dict(stateful_sets=[{"name": "db"}]),
            [region_document(("HDB_TOTAL_GB", 81920.0, 0.0))],
        )
        outcome = run_one(context, self.NAME)
        self.assertIn(("HDB-SIZING-ASSUMPTION", "WARN"), findings_of(outcome))
        self.assertEqual(context.demand_lines[0].demand.capacity_gb, 10)
        self.assert_sizing_assumption(
            outcome.result.findings,
            "StorageClass typo-class is missing from the manifests. Assumed "
            "hyperdisk-balanced volumes for worst-case sizing.",
        )

    def test_missing_volume_attributes_class_warns(self) -> None:
        workload = stateful_set("db", "hdb", "10Gi")
        claim = workload["spec"]["volumeClaimTemplates"][0]["spec"]
        claim["volumeAttributesClassName"] = "fast"
        context = make_context(
            [storage_class("hdb", type=HDB), workload],
            plan_dict(stateful_sets=[{"name": "db"}]),
            [region_document(("HDB_TOTAL_GB", 81920.0, 0.0))],
        )
        outcome = run_one(context, self.NAME)
        self.assert_sizing_assumption(
            outcome.result.findings,
            "VolumeAttributesClass fast is missing from the manifests. Sized "
            "the volumes with the StorageClass performance.",
        )

    def assert_sizing_assumption(
        self, findings: list[Finding], message: str
    ) -> None:
        """Asserts the one HDB-SIZING-ASSUMPTION finding of a validator run."""
        recommendation = (
            "Add the missing StorageClass or VolumeAttributesClass manifest so "
            "the sizing reflects the real disk type and performance."
        )
        (finding,) = (
            f for f in findings if f.rule_id == "HDB-SIZING-ASSUMPTION"
        )
        self.assertEqual(
            (finding.severity, finding.message, finding.recommendation),
            (
                Severity.WARN,
                message,
                recommendation,
            ),
        )


class ZonalPerformanceQuotaTest(unittest.TestCase):
    """Tests of the HDB-ZONAL-PERFORMANCE-QUOTA rule."""

    RULE = "HDB-ZONAL-PERFORMANCE-QUOTA"

    def zonal_findings(
        self, iops: ZonalQuota | None, throughput: ZonalQuota | None
    ) -> list[Finding]:
        """Returns the zonal findings for 100 nodes with 100 GB boot disks.

        Each node adds 600 IOPS and 150 MiB/s above the baseline, so the
        regional demand is 72,000 IOPS and 18,000 MiB/s with 20% headroom.
        """
        zonal = {}
        if iops:
            zonal["HDB_TOTAL_IOPS"] = iops
        if throughput:
            zonal["HDB_TOTAL_THROUGHPUT"] = throughput
        context = make_context(
            [compute_class("cc", rung("n4", HDB, 100))],
            plan_dict([("cc", 100)]),
            [region_document(("HDB_TOTAL_GB", 81920.0, 0.0))],
            zonal=zonal,
        )
        outcome = run_one(context, CapacityValidatorTest.NAME)
        # The zonal rule never requests quota.
        self.assertEqual(outcome.result.quota_requests, [])
        return [f for f in outcome.result.findings if f.rule_id == self.RULE]

    def test_warn_names_quota_zones_and_value(self) -> None:
        iops = ZonalQuota(
            70000.0,
            "cloud quotas us-central1-b override",
            ("us-central1-a", "us-central1-b"),
            5000.0,
            "us-central1-b",
        )
        unlimited = ZonalQuota(-1.0, "cloud quotas default", (), 0.0, "")
        self.assertEqual(
            self.zonal_findings(iops, unlimited),
            [
                Finding(
                    rule_id=self.RULE,
                    severity=Severity.WARN,
                    scope="example-project/us-central1",
                    message=(
                        "Worst-case projected HDB_TOTAL_IOPS usage in one "
                        "zone is 77,000 IOPS: 5,000 IOPS in use in the "
                        "busiest zone (us-central1-b) plus all 60,000 IOPS of "
                        "regional worst-case demand and 12,000 IOPS of 20% "
                        "safety headroom, against a zonal limit of 70,000 "
                        "IOPS (cloud quotas us-central1-b override, 110% of "
                        "the limit)."
                    ),
                    recommendation=(
                        "Spread the nodes across zones, or request "
                        "HDB-TOTAL-IOPS-per-project-zone of at least 80,000 "
                        "IOPS for each zone that the cluster uses. Zones of "
                        "us-central1: us-central1-a, us-central1-b. The CLI "
                        "generates no request for this quota because the "
                        "plan does not name zones."
                    ),
                ),
                Finding(
                    self.RULE,
                    Severity.PASS,
                    "example-project/us-central1",
                    "HDB-TOTAL-THROUGHPUT-per-project-zone is unlimited in "
                    "every zone of the region. Worst-case demand in one zone "
                    "is 18,000 MiB/s including headroom.",
                ),
            ],
        )

    def test_pass_within_limit_and_warn_without_zones(self) -> None:
        within = ZonalQuota(6000000.0, "cloud quotas default", (), 0.0, "")
        # 18,000 MiB/s of demand exceeds 17,999 MiB/s by 1 MiB/s.
        tight = ZonalQuota(17999.0, "cloud quotas default", (), 0.0, "")
        findings = self.zonal_findings(within, tight)
        self.assertEqual(
            (findings[0].severity, findings[0].message),
            (
                Severity.PASS,
                (
                    "Worst-case projected HDB_TOTAL_IOPS usage in one zone is "
                    "72,000 IOPS: 0 IOPS in use in the busiest zone plus all "
                    "60,000 IOPS of regional worst-case demand and 12,000 "
                    "IOPS of 20% safety headroom, against a zonal limit of "
                    "6,000,000 IOPS (cloud quotas default, 1.2% of the "
                    "limit)."
                ),
            ),
        )
        self.assertEqual(findings[1].severity, Severity.WARN)
        self.assertEqual(
            findings[1].recommendation,
            "Spread the nodes across zones, or request "
            "HDB-TOTAL-THROUGHPUT-per-project-zone of at least 18,000 MiB/s "
            "for each zone that the cluster uses. The CLI generates no "
            "request for this quota because the plan does not name zones.",
        )

    def test_info_when_zonal_limits_are_not_reported(self) -> None:
        findings = self.zonal_findings(None, None)
        self.assertEqual(
            [(f.severity, f.message, f.recommendation) for f in findings],
            [
                (
                    Severity.INFO,
                    (
                        f"The quota source reported no zonal {metric} "
                        f"limits. Worst-case demand in one zone is {demand} "
                        "including headroom."
                    ),
                    (
                        "Run the CLI with --live, or confirm the limits with: "
                        f"gcloud quotas info describe {quota_id} "
                        "--service=compute.googleapis.com "
                        "--project=example-project"
                    ),
                )
                for metric, demand, quota_id in (
                    (
                        "HDB_TOTAL_IOPS",
                        "72,000 IOPS",
                        "HDB-TOTAL-IOPS-per-project-zone",
                    ),
                    (
                        "HDB_TOTAL_THROUGHPUT",
                        "18,000 MiB/s",
                        "HDB-TOTAL-THROUGHPUT-per-project-zone",
                    ),
                )
            ],
        )


if __name__ == "__main__":
    unittest.main()
