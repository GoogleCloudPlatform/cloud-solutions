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

"""Tests of Hyperdisk Balanced sizing arithmetic."""

import unittest

from preflight.models import HDB, HDB_HA, DiskDemand
from preflight.sizing import (
    apply_headroom,
    default_hdb_iops,
    default_hdb_throughput,
    hyperdisk_volume_demand,
    max_demand,
    round_up,
)
from preflight.values import MAX_INPUT_INTEGER


class HyperdiskSizingTest(unittest.TestCase):
    """Tests of Hyperdisk Balanced performance defaults and demand math."""

    def test_default_performance_formulas(self) -> None:
        self.assertEqual(default_hdb_iops(4), 2000)
        self.assertEqual(default_hdb_iops(6), 3000)
        self.assertEqual(default_hdb_iops(50), 3300)
        # 6 x 30,000 + 3,000 = 183,000 IOPS exceeds the 160,000 cap.
        self.assertEqual(default_hdb_iops(30000), 160000)
        self.assertEqual(default_hdb_throughput(6), 140)
        self.assertEqual(default_hdb_throughput(50), 215)
        # ceil(1.5 x 51 + 140) = ceil(216.5) = 217 MiB/s.
        self.assertEqual(default_hdb_throughput(51), 217)
        self.assertEqual(default_hdb_throughput(2000), 2400)

    def test_volume_demand_counts_only_above_baseline(self) -> None:
        demand = hyperdisk_volume_demand
        # 100 GiB provisions 3,600 IOPS and 290 MiB/s by default, so 600
        # IOPS and 150 MiB/s count above the free baseline.
        self.assertEqual(
            demand(HDB, 100),
            DiskDemand(100, 600, 150, 100, 3600, 290),
        )
        self.assertEqual(
            demand(HDB, 50, 3600, 200),
            DiskDemand(50, 600, 60, 50, 3600, 200),
        )
        # 2 GiB rounds up to the 4 GiB minimum, whose 2,000 IOPS and
        # 140 MiB/s stay within the free baseline.
        self.assertEqual(
            demand(HDB, 2),
            DiskDemand(4, 0, 0, 4, 2000, 140),
        )

    def test_high_availability_doubles_capacity(self) -> None:
        self.assertEqual(
            hyperdisk_volume_demand(HDB_HA, 100),
            DiskDemand(200, 600, 150, 100, 3600, 290),
        )

    def test_high_availability_caps_default_iops(self) -> None:
        # 6 x 20,000 + 3,000 = 123,000 IOPS stays under the zonal
        # 160,000 cap, but High Availability volumes stop at 100,000.
        self.assertEqual(default_hdb_iops(20000), 123000)
        self.assertEqual(default_hdb_iops(20000, HDB), 123000)
        self.assertEqual(default_hdb_iops(20000, HDB_HA), 100000)
        # The cap starts above (100,000 - 3,000) / 6 = 16,166.7 GiB.
        self.assertEqual(default_hdb_iops(16166, HDB_HA), 99996)
        self.assertEqual(default_hdb_iops(16167, HDB_HA), 100000)
        self.assertEqual(default_hdb_iops(6, HDB_HA), 3000)
        self.assertEqual(
            hyperdisk_volume_demand(HDB_HA, 20000),
            DiskDemand(40000, 97000, 2260, 20000, 100000, 2400),
        )

    def test_other_disk_types_have_no_demand(self) -> None:
        for disk_type in ("pd-balanced", "pd-ssd", "hyperdisk-extreme", ""):
            with self.subTest(disk_type=disk_type):
                self.assertEqual(
                    hyperdisk_volume_demand(disk_type, 100),
                    DiskDemand(),
                )

    def test_headroom_rounding_and_max(self) -> None:
        self.assertEqual(apply_headroom(300, 20), 360)
        # 80,480 x 1.2 = 96,576, and 7 x 1.2 = 8.4 rounds up to 9.
        self.assertEqual(apply_headroom(80480, 20), 96576)
        self.assertEqual(apply_headroom(7, 20), 9)
        self.assertEqual(apply_headroom(100, 0), 100)
        # 100,672 / 1,024 = 98.3, which rounds up to 99 x 1,024 = 101,376.
        self.assertEqual(round_up(100672, 1024), 101376)
        self.assertEqual(round_up(1024, 1024), 1024)
        self.assertEqual(round_up(1.5, 1), 2)
        self.assertEqual(round_up(0, 1024), 0)
        self.assertEqual(round_up(1024.25, 1024), 2048)
        # Float division rounds 2**60 + 1 down to 2**60. Integer ceiling
        # division stays exact up to MAX_INPUT_INTEGER.
        self.assertEqual(round_up(2**60 + 1, 1024), 2**60 + 1024)
        self.assertEqual(round_up(float(2**60), 1024), 2**60)
        self.assertEqual(
            round_up(MAX_INPUT_INTEGER, 10000), 9223372036854780000
        )
        self.assertEqual(
            max_demand(
                [
                    DiskDemand(10, 500, 1),
                    DiskDemand(5, 900, 2),
                ]
            ),
            DiskDemand(10, 900, 2),
        )


if __name__ == "__main__":
    unittest.main()
