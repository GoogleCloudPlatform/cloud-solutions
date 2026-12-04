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

"""Tests of live quota discovery with gcloud."""

import subprocess
import unittest
from typing import Any, ClassVar
from unittest import mock

from preflight.live_quota import (
    CLOUD_QUOTAS_SOURCE,
    HDB_QUOTA_IDS,
    MAX_GCLOUD_ERROR_LENGTH,
    QuotaLimit,
    fetch_live_quotas,
    fetch_region_quota,
    gcloud_error_summary,
    hyperdisk_usage,
    index_quota_limits,
    regional_limit,
    run_gcloud_json,
    zonal_quota,
)
from preflight.models import (
    CAPACITY,
    HDB,
    IOPS,
    THROUGHPUT,
    DiskDemand,
    PreflightError,
)
from preflight.quotas import QuotaValue, ZonalQuota

from .helpers import (
    ZONES,
    FakeRunner,
    cloud_quota_infos,
    limit_entry,
    quota_info,
    region_document,
)

ZONAL_IOPS = "HDB-TOTAL-IOPS-per-project-zone"


class CloudQuotasParsingTest(unittest.TestCase):
    """Tests of the Cloud Quotas limit parsing and selection."""

    def zonal(
        self,
        *entries: dict[str, Any],
        usage: dict[str, DiskDemand] | None = None,
    ) -> ZonalQuota | None:
        """Returns the zonal IOPS quota of us-central1 for the entries."""
        limits = index_quota_limits(cloud_quota_infos(*entries))
        return zonal_quota(limits, IOPS, "us-central1", usage or {})

    def test_index_keeps_only_hyperdisk_balanced_quotas(self) -> None:
        limits = index_quota_limits(cloud_quota_infos())
        self.assertEqual(set(limits), HDB_QUOTA_IDS)
        self.assertEqual(
            limits["HDB-TOTAL-GB-per-project-region"],
            [
                QuotaLimit(
                    {"region": "us-central1"}, ("us-central1",), 20480.0
                ),
                QuotaLimit({}, ("us-east1", "us-west1"), 500.0),
            ],
        )
        # The JSON form omits a value of 0, so an entry without a value has
        # a limit of 0 instead of disappearing.
        with self.assertLogs("preflight.live_quota", "WARNING") as logs:
            zero = index_quota_limits(
                [quota_info(ZONAL_IOPS, {"details": {}}, limit_entry("7"))]
            )
        self.assertEqual(
            zero,
            {ZONAL_IOPS: [QuotaLimit({}, (), 0.0), QuotaLimit({}, (), 7.0)]},
        )
        message = (
            "WARNING:preflight.live_quota:Cloud Quotas reported no value for "
            f"{ZONAL_IOPS} default. Assumed a limit of 0."
        )
        self.assertEqual(logs.output, [message])

    def test_zero_override_never_falls_back_to_the_default(self) -> None:
        infos = [
            quota_info(
                "HDB-TOTAL-GB-per-project-region",
                {"details": {}, "dimensions": {"region": "us-central1"}},
                limit_entry("81920", locations=("us-central1",)),
            )
        ]
        with self.assertLogs("preflight.live_quota", "WARNING") as logs:
            limits = index_quota_limits(infos)
        self.assertEqual(regional_limit(limits, CAPACITY, "us-central1"), 0.0)
        self.assertIn("{'region': 'us-central1'}", logs.output[0])

    def test_missing_quota_ids_log_a_warning(self) -> None:
        with self.assertLogs("preflight.live_quota", "WARNING") as logs:
            self.assertEqual(
                index_quota_limits([quota_info("CPUS-per-project-region")]),
                {},
            )
        quota_ids = ", ".join(sorted(HDB_QUOTA_IDS))
        self.assertTrue(
            logs.output[0].endswith(
                f"Cloud Quotas returned none of the quota IDs {quota_ids}."
            )
        )

    def test_regional_limit_override_default_and_unlimited(self) -> None:
        limits = index_quota_limits(cloud_quota_infos())
        self.assertEqual(regional_limit(limits, CAPACITY, "us-central1"), 20480)
        self.assertEqual(regional_limit(limits, CAPACITY, "us-west1"), 500.0)
        self.assertEqual(regional_limit(limits, IOPS, "us-central1"), -1.0)
        self.assertEqual(
            regional_limit(limits, THROUGHPUT, "us-central1"), -1.0
        )
        # The default entries apply only to their applicable locations.
        self.assertIsNone(regional_limit(limits, THROUGHPUT, "us-east1"))
        self.assertIsNone(regional_limit(limits, CAPACITY, "europe-west4"))
        self.assertIsNone(regional_limit({}, CAPACITY, "us-central1"))

    def test_default_limits_match_applicable_locations(self) -> None:
        limits = index_quota_limits(
            [
                quota_info(
                    "HDB-TOTAL-GB-per-project-region",
                    limit_entry("100", ["us-east1"]),
                    limit_entry("300"),
                    limit_entry("200", ["us-central1"]),
                ),
                quota_info(
                    ZONAL_IOPS,
                    limit_entry("7000", ["us-central1-a", "us-central1-b"]),
                    limit_entry("5000", ["us-central1-c", "us-east1-b"]),
                ),
            ]
        )
        # A default that lists the region wins over the default without
        # applicable locations, which covers every other region.
        self.assertEqual(
            [
                regional_limit(limits, CAPACITY, region)
                for region in ("us-central1", "us-east1", "europe-west4")
            ],
            [200.0, 100.0, 300.0],
        )
        # Each zone takes the limit of the default entry that lists it, so
        # the smallest applies, wherever the entry sits in the list.
        self.assertEqual(
            zonal_quota(limits, IOPS, "us-central1", {}),
            ZonalQuota(5000.0, "cloud quotas default", ZONES[:3], 0.0, ""),
        )
        self.assertEqual(
            zonal_quota(limits, IOPS, "us-east1", {}),
            ZonalQuota(
                5000.0, "cloud quotas default", ("us-east1-b",), 0.0, ""
            ),
        )
        self.assertIsNone(zonal_quota(limits, IOPS, "europe-west4", {}))

    def test_zonal_default_applies_to_every_zone(self) -> None:
        usage = {
            "us-central1-a": DiskDemand(iops=12000),
            "us-central1-b": DiskDemand(iops=12000),
            "us-central1-c": DiskDemand(iops=1200),
        }
        self.assertEqual(
            self.zonal(usage=usage),
            # Equal usage resolves to the first zone name.
            ZonalQuota(
                6000000.0,
                "cloud quotas default",
                ZONES,
                12000.0,
                "us-central1-a",
            ),
        )
        self.assertEqual(
            self.zonal(),
            ZonalQuota(6000000.0, "cloud quotas default", ZONES, 0.0, ""),
        )

    def test_zone_override_wins_and_smallest_limit_applies(self) -> None:
        lower = self.zonal(
            limit_entry("4000000", ["us-central1-b"], zone="us-central1-b"),
            limit_entry("6000000", ["us-central1-a", "us-central1-c"]),
        )
        self.assertEqual(
            lower,
            ZonalQuota(
                4000000.0,
                "cloud quotas us-central1-b override",
                ZONES[:3],
                0.0,
                "",
            ),
        )
        # A raised zone does not lift the default of the other zones, and a
        # zone of another region does not apply.
        raised = self.zonal(
            limit_entry("8000000", ["us-central1-a"], zone="us-central1-a"),
            limit_entry("100", ["us-east1-b"], zone="us-east1-b"),
            limit_entry("6000000", ["us-central1-b", "us-east1-b"]),
        )
        self.assertEqual(
            raised,
            ZonalQuota(6000000.0, "cloud quotas default", ZONES[:2], 0.0, ""),
        )

    def test_default_without_locations_stays_a_candidate(self) -> None:
        quota = self.zonal(
            limit_entry("8000000", ["us-central1-a"], zone="us-central1-a"),
            limit_entry("6000000"),
        )
        self.assertEqual(
            quota,
            ZonalQuota(
                6000000.0, "cloud quotas default", ("us-central1-a",), 0.0, ""
            ),
        )

    def test_unlimited_zones_never_constrain(self) -> None:
        mixed = self.zonal(
            limit_entry("-1", ["us-central1-a"], zone="us-central1-a"),
            limit_entry("5000", ["us-central1-b"]),
        )
        self.assertEqual(
            (mixed.limit, mixed.limit_source) if mixed else None,
            (5000.0, "cloud quotas default"),
        )
        unlimited = self.zonal(limit_entry("-1", ZONES))
        self.assertEqual(unlimited.limit if unlimited else None, -1.0)

    def test_missing_zonal_entries_report_nothing(self) -> None:
        limits = index_quota_limits(cloud_quota_infos())
        self.assertIsNone(zonal_quota({}, IOPS, "us-central1", {}))
        self.assertIsNone(zonal_quota(limits, IOPS, "europe-west4", {}))
        # Overrides of another region's zones without a default leave the
        # region without a zonal limit.
        other = quota_info(
            ZONAL_IOPS, limit_entry("5", ["us-east1-b"], zone="us-east1-b")
        )
        self.assertIsNone(
            zonal_quota(index_quota_limits([other]), IOPS, "us-central1", {})
        )

    def test_malformed_entries_raise_exact_errors(self) -> None:
        prefix = f"{ZONAL_IOPS} dimensionsInfos[0]"
        cases: list[tuple[Any, str]] = [
            ("bad", "quotas info list output must be a list."),
            ([5], "quotas info list entry 0 must be a mapping."),
            (
                [{"quotaId": ZONAL_IOPS, "dimensionsInfos": {}}],
                f"{ZONAL_IOPS} dimensionsInfos must be a list.",
            ),
            (
                [{"quotaId": ZONAL_IOPS, "dimensionsInfos": ["x"]}],
                f"{prefix} must be a mapping.",
            ),
            (
                [quota_info(ZONAL_IOPS, {"details": "x"})],
                f"{prefix} details must be a mapping.",
            ),
            (
                [quota_info(ZONAL_IOPS, limit_entry("abc"))],
                "Invalid quota value: 'abc'",
            ),
            (
                [quota_info(ZONAL_IOPS, limit_entry("nan"))],
                f"{ZONAL_IOPS} limit must be a finite number.",
            ),
            (
                [quota_info(ZONAL_IOPS, limit_entry("-5"))],
                (
                    f"{ZONAL_IOPS} limit must be zero or more, or -1 for "
                    "unlimited."
                ),
            ),
            (
                [
                    quota_info(
                        ZONAL_IOPS,
                        {"details": {"value": "1"}, "dimensions": "x"},
                    )
                ],
                f"{prefix} dimensions must be a mapping.",
            ),
            (
                [
                    quota_info(
                        ZONAL_IOPS,
                        {"details": {"value": "1"}, "applicableLocations": 1},
                    )
                ],
                f"{prefix} applicableLocations must be a list.",
            ),
        ]
        for infos, message in cases:
            with (
                self.subTest(message=message),
                self.assertRaises(PreflightError) as caught,
            ):
                index_quota_limits(infos)
            self.assertEqual(str(caught.exception), message)


class LiveQuotaTest(unittest.TestCase):
    """Tests of live quota discovery through a fake gcloud runner."""

    DISKS: ClassVar[list[dict[str, Any]]] = [
        {
            "type": "https://compute/zones/us-central1-a/diskTypes/"
            "hyperdisk-balanced",
            "zone": "https://compute/zones/us-central1-a",
            "sizeGb": "100",
            "provisionedIops": "13000",
            "provisionedThroughput": "640",
        },
        {
            "type": "https://compute/regions/us-central1/diskTypes/"
            "hyperdisk-balanced-high-availability",
            "region": "https://compute/regions/us-central1",
            "replicaZones": [
                "https://compute/zones/us-central1-a",
                "https://compute/zones/us-central1-b",
            ],
            "sizeGb": "50",
            "provisionedIops": "5000",
            "provisionedThroughput": "240",
        },
        # Without performance fields, the 200 GB disk uses the defaults of
        # 4,200 IOPS and 440 MiB/s.
        {
            "type": "hyperdisk-balanced",
            "zone": "us-central1-c",
            "sizeGb": "200",
        },
        {
            "type": "hyperdisk-balanced",
            "zone": "https://compute/zones/us-east1-b",
            "sizeGb": "500",
            "provisionedIops": "90000",
        },
        {"type": "pd-balanced", "zone": "zones/us-central1-a", "sizeGb": "9"},
    ]

    def runner(self, **overrides: Any) -> FakeRunner:
        """Returns a fake runner. Keyword arguments replace responses."""
        responses = {
            "compute regions": region_document(("CPUS", 24.0, 0.0)),
            "quotas info": cloud_quota_infos(),
            "compute disks": self.DISKS,
        }
        responses.update(
            {key.replace("_", " "): value for key, value in overrides.items()}
        )
        return FakeRunner(responses)

    def test_hyperdisk_usage_per_region_and_zone(self) -> None:
        total, zones = hyperdisk_usage(self.DISKS, "us-central1")
        # Capacity counts the 100 GB and 200 GB zonal disks and twice the
        # 50 GB HA disk, but not the us-east1 disk or the Persistent Disk.
        # Performance counts only the part above the 3,000 IOPS and 140 MiB/s
        # baseline: 10,000 + 2,000 + 1,200 IOPS and 500 + 100 + 300 MiB/s.
        self.assertEqual(
            (total.capacity_gb, total.iops, total.throughput_mibps),
            (400, 13200, 900),
        )
        # The HA disk counts in full in both replica zones.
        self.assertEqual(
            {
                zone: (usage.iops, usage.throughput_mibps)
                for zone, usage in zones.items()
            },
            {
                "us-central1-a": (12000, 600),
                "us-central1-b": (2000, 100),
                "us-central1-c": (1200, 300),
            },
        )
        bad = {"type": "hyperdisk-balanced", "zone": "us-central1-a"}
        for field in ("sizeGb", "provisionedIops", "provisionedThroughput"):
            with (
                self.subTest(field=field),
                self.assertRaises(PreflightError) as caught,
            ):
                hyperdisk_usage(
                    [{**bad, field: "1.5", "name": "d1"}], "us-central1"
                )
            self.assertEqual(
                str(caught.exception), f"Invalid {field} for disk 'd1'."
            )

    def test_storage_pool_disks_log_a_warning(self) -> None:
        pooled = [
            {
                "type": "hyperdisk-balanced",
                "zone": "us-central1-a",
                "sizeGb": "100",
                "storagePool": "projects/p/zones/us-central1-a/storagePools/s",
            },
            # Pool disks in other regions do not count toward the warning.
            {
                "type": "hyperdisk-balanced",
                "zone": "us-east1-b",
                "sizeGb": "100",
                "storagePool": "projects/p/zones/us-east1-b/storagePools/s",
            },
        ]
        with self.assertLogs("preflight.live_quota", "WARNING") as logs:
            total, _ = hyperdisk_usage([*self.DISKS, *pooled], "us-central1")
        # The pool disk still counts as a standalone 100 GB disk.
        self.assertEqual(total.capacity_gb, 500)
        message = (
            "WARNING:preflight.live_quota:Counted 1 Hyperdisk Balanced disks "
            "in storage pools in us-central1 as standalone disks. Confirm the "
            "usage in the Google Cloud console."
        )
        self.assertEqual(logs.output, [message])
        with self.assertNoLogs("preflight.live_quota", "WARNING"):
            hyperdisk_usage(self.DISKS, "us-central1")

    def test_cloud_quotas_fill_regional_and_zonal_quota(self) -> None:
        runner = self.runner()
        limits = index_quota_limits(cloud_quota_infos())
        quota = fetch_region_quota(
            "proj-a", "us-central1", runner, limits, self.DISKS
        )
        self.assertEqual(quota.project_id, "proj-a")
        self.assertEqual(
            {
                name: quota.metrics[name]
                for name in (
                    "HDB_TOTAL_GB",
                    "HDB_TOTAL_IOPS",
                    "HDB_TOTAL_THROUGHPUT",
                )
            },
            {
                "HDB_TOTAL_GB": QuotaValue(20480.0, 400.0, CLOUD_QUOTAS_SOURCE),
                "HDB_TOTAL_IOPS": QuotaValue(
                    -1.0, 13200.0, CLOUD_QUOTAS_SOURCE
                ),
                "HDB_TOTAL_THROUGHPUT": QuotaValue(
                    -1.0, 900.0, CLOUD_QUOTAS_SOURCE
                ),
            },
        )
        self.assertEqual(
            quota.zonal,
            {
                "HDB_TOTAL_IOPS": ZonalQuota(
                    6000000.0,
                    "cloud quotas default",
                    ZONES,
                    12000.0,
                    "us-central1-a",
                ),
                "HDB_TOTAL_THROUGHPUT": ZonalQuota(
                    2000000.0,
                    "cloud quotas default",
                    ZONES,
                    600.0,
                    "us-central1-a",
                ),
            },
        )
        # The caller reads the disk inventory once per project.
        self.assertEqual(
            [call[:3] for call in runner.calls],
            [["compute", "regions", "describe"]],
        )

    def test_regions_describe_values_win(self) -> None:
        runner = self.runner(
            compute_regions=region_document(
                ("HDB_TOTAL_GB", 81920.0, 1.0), ("HDB_TOTAL_IOPS", 50000.0, 9.0)
            )
        )
        limits = index_quota_limits(cloud_quota_infos())
        quota = fetch_region_quota(
            "proj-a", "us-central1", runner, limits, self.DISKS
        )
        self.assertEqual(
            quota.metrics["HDB_TOTAL_GB"],
            QuotaValue(81920.0, 1.0, "regions describe"),
        )
        self.assertEqual(
            quota.metrics["HDB_TOTAL_IOPS"],
            QuotaValue(50000.0, 9.0, "regions describe"),
        )
        self.assertEqual(
            quota.metrics["HDB_TOTAL_THROUGHPUT"].source, CLOUD_QUOTAS_SOURCE
        )
        self.assertEqual(
            set(quota.zonal), {"HDB_TOTAL_IOPS", "HDB_TOTAL_THROUGHPUT"}
        )

    def test_project_wide_lists_run_once_per_project(self) -> None:
        runner = self.runner()
        quotas = fetch_live_quotas(
            [
                ("proj-a", "us-central1"),
                ("proj-a", "us-east1"),
                ("proj-b", "us-central1"),
            ],
            runner,
        )
        self.assertEqual(
            [call for call in runner.calls if call[0] == "quotas"],
            [
                [
                    "quotas",
                    "info",
                    "list",
                    "--service=compute.googleapis.com",
                    f"--project={project}",
                ]
                for project in ("proj-a", "proj-b")
            ],
        )
        self.assertEqual(
            [call for call in runner.calls if call[:2] == ["compute", "disks"]],
            [
                [
                    "compute",
                    "disks",
                    "list",
                    f"--project={project}",
                    "--filter=type~hyperdisk-balanced",
                ]
                for project in ("proj-a", "proj-b")
            ],
        )
        self.assertEqual(
            [
                call[3]
                for call in runner.calls
                if call[:2] == ["compute", "regions"]
            ],
            ["us-central1", "us-east1", "us-central1"],
        )
        # The us-east1 disk counts only in us-east1.
        self.assertEqual(
            quotas[("proj-a", "us-east1")].metrics["HDB_TOTAL_GB"],
            QuotaValue(500.0, 500.0, CLOUD_QUOTAS_SOURCE),
        )
        # us-east1 uses the default capacity limit and has no listed zones,
        # so its zonal quota is not reported.
        east = quotas[("proj-a", "us-east1")]
        self.assertEqual(east.metrics["HDB_TOTAL_GB"].limit, 500.0)
        self.assertEqual(east.zonal, {})
        self.assertEqual(len(quotas[("proj-b", "us-central1")].zonal), 2)

    def test_failures_degrade_to_unreported_quota(self) -> None:
        cases = {
            "quotas list fails": self.runner(
                quotas_info=PreflightError("API disabled")
            ),
            "disks list fails": self.runner(
                compute_disks=PreflightError("denied")
            ),
            "malformed disk": self.runner(
                compute_disks=[
                    {"type": HDB, "zone": "us-central1-a", "sizeGb": "x"}
                ]
            ),
        }
        for case, runner in cases.items():
            with self.subTest(case=case):
                quotas = fetch_live_quotas([("proj-a", "us-central1")], runner)
                quota = quotas[("proj-a", "us-central1")]
                self.assertEqual(list(quota.metrics), ["CPUS"])
                self.assertEqual(quota.zonal, {})
        # Without Cloud Quotas limits, the CLI skips the disk inventory.
        runner = self.runner(quotas_info=PreflightError("API disabled"))
        fetch_live_quotas([("proj-a", "us-central1")], runner)
        self.assertEqual(
            [call[:2] for call in runner.calls],
            [["quotas", "info"], ["compute", "regions"]],
        )
        self.assertEqual(
            list(
                fetch_region_quota(
                    "proj-a", "us-central1", self.runner(), {}, None
                ).metrics
            ),
            ["CPUS"],
        )
        # Without a regional entry, Cloud Quotas leaves the metric unset.
        limits = index_quota_limits(cloud_quota_infos()[1:])
        quota = fetch_region_quota(
            "proj-a", "us-central1", self.runner(), limits, self.DISKS
        )
        self.assertNotIn("HDB_TOTAL_GB", quota.metrics)
        self.assertIn("HDB_TOTAL_IOPS", quota.metrics)


class RunGcloudJsonTest(unittest.TestCase):
    """Tests of the read-only gcloud command runner."""

    def test_success_parses_json(self) -> None:
        completed = subprocess.CompletedProcess([], 0, stdout='{"a": 1}')
        with mock.patch.object(
            subprocess, "run", return_value=completed
        ) as run:
            result = run_gcloud_json(["compute", "regions"])
        self.assertEqual(result, {"a": 1})
        command = run.call_args.args[0]
        self.assertEqual(command[0], "gcloud")
        self.assertIn("--format=json", command)

    def test_failures_raise_preflight_errors(self) -> None:
        errors = [
            FileNotFoundError(),
            PermissionError(),
            subprocess.CalledProcessError(1, "gcloud", stderr="denied"),
            subprocess.TimeoutExpired("gcloud", 1),
        ]
        for error in errors:
            with (
                self.subTest(error=type(error).__name__),
                mock.patch.object(subprocess, "run", side_effect=error),
                self.assertRaises(PreflightError),
            ):
                run_gcloud_json(["info"])
        bad = subprocess.CompletedProcess([], 0, stdout="not json")
        with (
            mock.patch.object(subprocess, "run", return_value=bad),
            self.assertRaises(PreflightError),
        ):
            run_gcloud_json(["info"])

    def test_failure_repeats_only_a_bounded_summary(self) -> None:
        stderr = (
            "ERROR: (gcloud.compute.regions.describe) PERMISSION_DENIED: "
            + "x" * 500
            + "\nhttps://console.example/activate\n- '@type': ErrorInfo\n"
        )
        error = subprocess.CalledProcessError(1, "gcloud", stderr=stderr)
        with (
            mock.patch.object(subprocess, "run", side_effect=error),
            self.assertRaises(PreflightError) as caught,
        ):
            run_gcloud_json(["compute", "regions"])
        message = str(caught.exception)
        self.assertIn("PERMISSION_DENIED", message)
        self.assertNotIn("\n", message)
        self.assertNotIn("console.example", message)
        summary = gcloud_error_summary(stderr)
        self.assertEqual(len(summary), MAX_GCLOUD_ERROR_LENGTH + len("..."))
        self.assertEqual(gcloud_error_summary("\n  \n"), "no error output")


if __name__ == "__main__":
    unittest.main()
