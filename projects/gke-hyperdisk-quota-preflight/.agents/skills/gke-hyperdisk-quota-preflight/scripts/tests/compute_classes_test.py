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

"""Tests of ComputeClass parsing."""

import unittest
from collections.abc import Mapping
from typing import Any

from preflight.compute_classes import machine_label, parse_compute_class
from preflight.models import HDB, PreflightError
from preflight.specs import Rung
from preflight.values import MAX_REPORT_TEXT_LENGTH

from .helpers import compute_class, rung


class ComputeClassParsingTest(unittest.TestCase):
    """Tests of ComputeClass rung parsing and boot disk selection."""

    def parse(self, *priorities: Mapping[str, Any]) -> tuple[Rung, ...]:
        """Returns the parsed rungs of a ComputeClass with these priorities."""
        return parse_compute_class(compute_class("cc", *priorities)).rungs

    def test_machine_type_family_and_pd_default(self) -> None:
        # The CLI derives the n2d family from the machine type, so the rung
        # gets the Persistent Disk default instead of the worst-case
        # assumption for unspecified hardware.
        (parsed,) = self.parse({"machineType": "n2d-custom-48-122880"})
        self.assertEqual(parsed.boot_disk_type, "pd-balanced")
        self.assertEqual(parsed.boot_disk_size_gb, 100)
        self.assertFalse(parsed.assumed)

    def test_gen4_rungs_always_use_hyperdisk(self) -> None:
        default, misconfigured = self.parse(
            rung("n4"), rung("c4", "pd-balanced")
        )
        self.assertEqual(default.boot_disk_type, HDB)
        self.assertEqual(misconfigured.boot_disk_type, HDB)
        self.assertFalse(misconfigured.assumed)

    def test_other_hyperdisk_only_series_size_hyperdisk(self) -> None:
        for family in (
            "a4",
            "a4x",
            "a5x",
            "c4n",
            "ct6e",
            "e4",
            "g4",
            "h4d",
            "m4n",
            "tpu7x",
            "z4d",
            "z4m",
        ):
            with self.subTest(family=family):
                (parsed,) = self.parse(rung(family, "pd-balanced"))
                self.assertEqual(parsed.boot_disk_type, HDB)
                self.assertFalse(parsed.assumed)

    def test_a3_ultra_gpu_and_bare_metal_size_hyperdisk(self) -> None:
        for priority in (
            {"machineType": "a3-ultragpu-8g"},
            # Bare metal instances attach only Hyperdisk, even in c3.
            {"machineType": "c3-highcpu-192-metal"},
            {"machineFamily": "a3", "gpu": {"type": "nvidia-h200-141gb"}},
            # TPU v6e and TPU7x machine types support only Hyperdisk.
            {"machineType": "ct6e-standard-4t"},
            {"machineType": "tpu7x-standard-4t"},
        ):
            with self.subTest(priority=priority):
                (parsed,) = self.parse(
                    {**priority, "storage": {"bootDiskType": "pd-ssd"}}
                )
                self.assertEqual(parsed.boot_disk_type, HDB)
                self.assertFalse(parsed.assumed)
        # The GPU type selects A4, so the rung sizes as Hyperdisk Balanced
        # without the worst-case assumption for unspecified hardware.
        for accelerator in (
            {"gpu": {"type": "nvidia-b200"}},
            {"gpu": {"type": "nvidia-vr200"}},
            {"tpu": {"type": "tpu-v6e-slice", "count": 4}},
            {"tpu": {"type": "tpu7x", "count": 4}},
        ):
            with self.subTest(accelerator=accelerator):
                (parsed,) = self.parse(
                    {**accelerator, "storage": {"bootDiskType": "pd-ssd"}}
                )
                self.assertEqual(
                    (parsed.boot_disk_type, parsed.assumed), (HDB, False)
                )

    def test_a3_high_keeps_persistent_disk(self) -> None:
        (parsed,) = self.parse(
            {
                "machineType": "a3-highgpu-8g",
                "storage": {"bootDiskType": "pd-ssd"},
            }
        )
        self.assertEqual(parsed.boot_disk_type, "pd-ssd")
        with self.assertRaisesRegex(PreflightError, "gpu must be a mapping"):
            self.parse({"machineFamily": "a3", "gpu": "h200"})
        with self.assertRaisesRegex(PreflightError, "tpu must be a mapping"):
            self.parse({"machineFamily": "ct5p", "tpu": "v5p"})

    def test_tpu_series_with_persistent_disk_keep_it(self) -> None:
        (parsed,) = self.parse(
            {
                "tpu": {"type": "tpu-v5p-slice", "count": 4},
                "machineType": "ct5p-hightpu-4t",
                "storage": {"bootDiskType": "pd-balanced"},
            }
        )
        self.assertEqual(
            (parsed.boot_disk_type, parsed.assumed), ("pd-balanced", False)
        )

    def test_machine_label_is_bounded(self) -> None:
        long_type = "n2-" + "x" * 500
        self.assertEqual(
            machine_label({"machineType": long_type}),
            long_type[:MAX_REPORT_TEXT_LENGTH] + "...",
        )

    def test_unspecified_hardware_assumes_hyperdisk(self) -> None:
        (parsed,) = self.parse({"nodepools": ["pool-a"]})
        self.assertTrue(parsed.assumed)
        self.assertEqual(parsed.boot_disk_type, HDB)
        self.assertEqual(parsed.machine_label, "node pools pool-a")

    def test_rung_without_storage_uses_family_default(self) -> None:
        older, gen4 = self.parse(rung("n2"), rung("n4"))
        self.assertEqual(
            (older.boot_disk_type, older.boot_disk_size_gb),
            ("pd-balanced", 100),
        )
        self.assertEqual(
            (gen4.boot_disk_type, gen4.boot_disk_size_gb), (HDB, 100)
        )
        (sized,) = self.parse(rung("n2", "pd-standard", 80))
        self.assertEqual(
            (sized.boot_disk_type, sized.boot_disk_size_gb), ("pd-standard", 80)
        )

    def test_boot_disk_type_must_match_the_enum(self) -> None:
        message = (
            "ComputeClass cc priority 1.storage.bootDiskType must be one of "
            "hyperdisk-balanced, pd-balanced, pd-ssd, pd-standard."
        )
        for value in ("hyperdisk-extreme", "Hyperdisk-Balanced", "pd-extreme"):
            with (
                self.subTest(value=value),
                self.assertRaises(PreflightError) as caught,
            ):
                self.parse(rung("n4", value))
            self.assertEqual(str(caught.exception), message)
        with self.assertRaisesRegex(PreflightError, "must be a string"):
            self.parse(
                {"machineFamily": "n4", "storage": {"bootDiskType": True}}
            )

    def test_boot_disk_size_has_the_api_minimum(self) -> None:
        with self.assertRaises(PreflightError) as caught:
            self.parse(rung("n4", HDB, 9))
        self.assertEqual(
            str(caught.exception),
            "ComputeClass cc priority 1.storage.bootDiskSize must be at "
            "least 10.",
        )
        (smallest,) = self.parse(rung("n4", HDB, 10))
        self.assertEqual(smallest.boot_disk_size_gb, 10)

    def test_invalid_compute_classes_raise(self) -> None:
        with self.assertRaises(PreflightError):
            self.parse()
        with self.assertRaisesRegex(PreflightError, "unquoted"):
            self.parse(rung("n4", HDB, "50"))

    def test_provisioned_boot_disk_performance(self) -> None:
        priority = rung("n4", HDB, 200)
        priority["storage"]["bootDiskProvisionedIops"] = 10000
        priority["storage"]["bootDiskProvisionedThroughput"] = 500
        (tuned,) = self.parse(priority)
        self.assertEqual(tuned.boot_disk_iops, 10000)
        self.assertEqual(tuned.boot_disk_throughput_mibps, 500)
        # Rungs without the fields, or with explicit nulls, keep the
        # Compute Engine defaults.
        untuned = rung("c4", HDB, 200)
        untuned["storage"]["bootDiskProvisionedIops"] = None
        (default,) = self.parse(untuned)
        self.assertIsNone(default.boot_disk_iops)
        self.assertIsNone(default.boot_disk_throughput_mibps)

    def test_provisioned_boot_disk_performance_ranges(self) -> None:
        context = "ComputeClass cc priority 1.storage"
        for field, value, message in (
            ("bootDiskProvisionedIops", 2999, "must be at least 3000."),
            ("bootDiskProvisionedIops", 160001, "must be at most 160000."),
            ("bootDiskProvisionedThroughput", 139, "must be at least 140."),
            ("bootDiskProvisionedThroughput", 2401, "must be at most 2400."),
            ("bootDiskProvisionedIops", "6000", "must be an unquoted integer."),
        ):
            priority = rung("n4", HDB)
            priority["storage"][field] = value
            with (
                self.subTest(field=field, value=value),
                self.assertRaises(PreflightError) as caught,
            ):
                self.parse(priority)
            self.assertEqual(
                str(caught.exception), f"{context}.{field} {message}"
            )
        # The API accepts the boundary values.
        priority = rung("n4", HDB)
        priority["storage"]["bootDiskProvisionedIops"] = 160000
        priority["storage"]["bootDiskProvisionedThroughput"] = 140
        (boundary,) = self.parse(priority)
        self.assertEqual(
            (boundary.boot_disk_iops, boundary.boot_disk_throughput_mibps),
            (160000, 140),
        )

    def test_provisioned_performance_requires_hyperdisk_balanced(self) -> None:
        message = (
            "ComputeClass cc priority 1.storage sets bootDiskProvisionedIops "
            "or bootDiskProvisionedThroughput, which require bootDiskType: "
            "hyperdisk-balanced."
        )
        # Gen 4 rungs size Hyperdisk Balanced even without bootDiskType,
        # but the API still requires the explicit type for these fields.
        for disk_type in (None, "pd-balanced"):
            priority = rung("n4", disk_type)
            priority.setdefault("storage", {})[
                "bootDiskProvisionedThroughput"
            ] = 300
            with (
                self.subTest(disk_type=disk_type),
                self.assertRaises(PreflightError) as caught,
            ):
                self.parse(priority)
            self.assertEqual(str(caught.exception), message)

    def test_boot_disk_storage_pools(self) -> None:
        pools = [{"name": "boot-pool", "zone": "us-central1-a"}]
        # Storage Pools hold only Hyperdisk volumes, so an n2 rung without
        # bootDiskType sizes a Hyperdisk Balanced boot disk.
        (pooled,) = self.parse(
            {"machineFamily": "n2", "storage": {"bootDiskStoragePools": pools}}
        )
        self.assertEqual(pooled.boot_disk_type, HDB)
        self.assertFalse(pooled.assumed)
        self.assertTrue(pooled.uses_storage_pools)
        (unpooled,) = self.parse(rung("n4", HDB))
        self.assertFalse(unpooled.uses_storage_pools)
        priority = rung("n2", "pd-balanced")
        priority["storage"]["bootDiskStoragePools"] = pools
        with self.assertRaises(PreflightError) as caught:
            self.parse(priority)
        self.assertEqual(
            str(caught.exception),
            "ComputeClass cc priority 1.storage sets bootDiskStoragePools, "
            "which require bootDiskType: hyperdisk-balanced or no "
            "bootDiskType.",
        )
        with self.assertRaisesRegex(PreflightError, "must be a list"):
            self.parse(
                {
                    "machineFamily": "n4",
                    "storage": {"bootDiskStoragePools": "boot-pool"},
                }
            )


if __name__ == "__main__":
    unittest.main()
