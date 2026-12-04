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

"""Hyperdisk Balanced performance defaults and demand arithmetic."""

from __future__ import annotations

import decimal
import math
from collections.abc import Iterable

from preflight.models import HDB_CAPACITY_MULTIPLIERS, HDB_HA, DiskDemand

HDB_MIN_SIZE_GB = 4
HDB_SMALL_VOLUME_GB = 6
HDB_SMALL_VOLUME_IOPS_PER_GB = 500
HDB_IOPS_PER_GB = 6
HDB_THROUGHPUT_PER_GB = decimal.Decimal("1.5")
# The first 3,000 IOPS and 140 MiB/s of each volume are free baseline
# performance that does not count against the IOPS and throughput quotas.
HDB_BASELINE_IOPS = 3000
HDB_BASELINE_THROUGHPUT_MIBPS = 140
HDB_MAX_IOPS = 160000
# Hyperdisk Balanced High Availability volumes support at most 100,000
# IOPS, so their default IOPS stop at this cap instead of HDB_MAX_IOPS.
HDB_HA_MAX_IOPS = 100000
HDB_MAX_THROUGHPUT_MIBPS = 2400


def default_hdb_iops(size_gb: int, disk_type: str = "") -> int:
    """Returns the IOPS that Compute Engine provisions by default.

    Args:
        size_gb: Volume size in GiB.
        disk_type: Compute Engine disk type of the volume, which selects
            the IOPS cap.

    Returns:
        The default provisioned IOPS.
    """
    # Volumes up to 6 GiB use 500 IOPS per GiB instead of the linear
    # formula, which matches the Compute Engine default.
    if size_gb <= HDB_SMALL_VOLUME_GB:
        return HDB_SMALL_VOLUME_IOPS_PER_GB * size_gb
    max_iops = HDB_HA_MAX_IOPS if disk_type == HDB_HA else HDB_MAX_IOPS
    return min(max_iops, HDB_IOPS_PER_GB * size_gb + HDB_BASELINE_IOPS)


def default_hdb_throughput(size_gb: int) -> int:
    """Returns the throughput that Compute Engine provisions by default.

    Args:
        size_gb: Volume size in GiB.

    Returns:
        The default provisioned throughput in MiB/s.
    """
    if size_gb <= HDB_SMALL_VOLUME_GB:
        return HDB_BASELINE_THROUGHPUT_MIBPS
    throughput = HDB_THROUGHPUT_PER_GB * size_gb + HDB_BASELINE_THROUGHPUT_MIBPS
    # Round the fractional 1.5 MiB/s per GiB product up so the
    # estimate never understates throughput demand.
    return min(HDB_MAX_THROUGHPUT_MIBPS, math.ceil(throughput))


def hyperdisk_volume_demand(
    disk_type: str,
    size_gb: int,
    iops: int | None = None,
    throughput_mibps: int | None = None,
) -> DiskDemand:
    """Returns the quota-counted demand of one Hyperdisk Balanced volume.

    Args:
        disk_type: Compute Engine disk type of the volume.
        size_gb: Volume size in GiB.
        iops: Provisioned IOPS, or None for the Compute Engine default.
        throughput_mibps: Provisioned throughput, or None for the default.

    Returns:
        The demand, or zero demand for disk types outside Hyperdisk Balanced.
    """
    multiplier = HDB_CAPACITY_MULTIPLIERS.get(disk_type)
    # The CLI sizes only the Hyperdisk Balanced quotas, so disk types
    # without a capacity multiplier, such as Persistent Disk, add no
    # demand.
    if multiplier is None:
        return DiskDemand()
    # Smaller requests still consume the 4 GiB Hyperdisk Balanced
    # minimum.
    size = max(size_gb, HDB_MIN_SIZE_GB)
    provisioned_iops = (
        default_hdb_iops(size, disk_type) if iops is None else iops
    )
    provisioned_throughput = (
        default_hdb_throughput(size)
        if throughput_mibps is None
        else throughput_mibps
    )
    return DiskDemand(
        capacity_gb=size * multiplier,
        # Only performance above the free per-volume baseline counts
        # against quota. Clamp at zero for volumes below the baseline.
        iops=max(0, provisioned_iops - HDB_BASELINE_IOPS),
        throughput_mibps=max(
            0, provisioned_throughput - HDB_BASELINE_THROUGHPUT_MIBPS
        ),
        provisioned_gib=size,
        provisioned_iops=provisioned_iops,
        provisioned_throughput_mibps=provisioned_throughput,
    )


def max_demand(demands: Iterable[DiskDemand]) -> DiskDemand:
    """Returns the component-wise maximum of several demands.

    Args:
        demands: Demands to compare.

    Returns:
        The largest capacity, IOPS, and throughput across the demands.
    """
    # Take the maximum of each dimension independently because
    # different rungs can maximize capacity and performance. The
    # result is a worst case that no single rung needs to match.
    result = DiskDemand()
    for demand in demands:
        result = DiskDemand(
            capacity_gb=max(result.capacity_gb, demand.capacity_gb),
            iops=max(result.iops, demand.iops),
            throughput_mibps=max(
                result.throughput_mibps, demand.throughput_mibps
            ),
            provisioned_gib=max(result.provisioned_gib, demand.provisioned_gib),
            provisioned_iops=max(
                result.provisioned_iops, demand.provisioned_iops
            ),
            provisioned_throughput_mibps=max(
                result.provisioned_throughput_mibps,
                demand.provisioned_throughput_mibps,
            ),
        )
    return result


def apply_headroom(value: int, headroom_percent: float) -> int:
    """Adds the safety headroom to a demand value, rounding up.

    Args:
        value: Demand before headroom.
        headroom_percent: Safety headroom percentage.

    Returns:
        The demand including headroom.
    """
    # Use decimal arithmetic so float error cannot push an exact
    # result over an integer before rounding up: 100 with 10 percent
    # headroom yields 110, not 111.
    factor = 1 + decimal.Decimal(str(headroom_percent)) / 100
    return math.ceil(decimal.Decimal(value) * factor)


def round_up(value: float, increment: int) -> int:
    """Rounds a value up to the next multiple of increment.

    Args:
        value: Value to round.
        increment: Positive rounding increment.

    Returns:
        The rounded value.
    """
    # Integer ceiling division avoids the rounding error of float division
    # for integer values above 2**53.
    return (math.ceil(value) + increment - 1) // increment * increment
