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

"""Parsing of ComputeClass priority rungs and their boot disks."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from preflight.models import (
    HDB,
    PD_BALANCED,
    PD_SSD,
    PD_STANDARD,
    PreflightError,
)
from preflight.specs import ComputeClassSpec, Rung
from preflight.values import (
    as_int,
    as_list,
    as_mapping,
    as_str,
    object_name,
    report_text,
)

# Boot disk size that sizing uses when the rung does not set
# storage.bootDiskSize.
DEFAULT_BOOT_DISK_GB = 100
# Smallest storage.bootDiskSize that the ComputeClass API accepts.
MIN_BOOT_DISK_GB = 10

# Ranges of storage.bootDiskProvisionedIops and
# storage.bootDiskProvisionedThroughput (MiB/s) that the ComputeClass API
# accepts for hyperdisk-balanced boot disks in GKE 1.37.2-gke.1803000 and
# later.
BOOT_DISK_IOPS_RANGE = (3000, 160000)
BOOT_DISK_THROUGHPUT_RANGE = (140, 2400)

# Values of the ComputeClass storage.bootDiskType enum. The API server
# rejects other values, so the CLI rejects them too instead of guessing.
BOOT_DISK_TYPES = frozenset({HDB, PD_BALANCED, PD_SSD, PD_STANDARD})

# Machine series, including the Gen 4 series and the TPU v6e (ct6e) and
# TPU7x series, that support only Hyperdisk, so sizing always counts their
# boot disks as Hyperdisk Balanced. The Compute Engine machine series tables
# do not list E4 yet, and the GKE Persistent Disk CSI driver documentation
# names it among the series that require Hyperdisk.
HYPERDISK_ONLY_FAMILIES = frozenset(
    {
        "a4",
        "a4x",
        "a5x",
        "c4",
        "c4a",
        "c4d",
        "c4n",
        "ct6e",
        "e4",
        "g4",
        "h4d",
        "m4",
        "m4n",
        "n4",
        "n4a",
        "n4d",
        "tpu7x",
        "x4",
        "x5",
        "z4d",
        "z4m",
    }
)

# Bare metal machine type names end with this suffix, and bare metal
# instances attach only Hyperdisk, even in series such as c3 that otherwise
# support Persistent Disk.
BARE_METAL_SUFFIX = "-metal"

# Prefix of the A3 Ultra machine types, the only a3 machine types that
# support only Hyperdisk.
A3_ULTRA_PREFIX = "a3-ultragpu"

# Machine series that mix machine types with and without Persistent Disk
# support, mapped to the prefixes of their Hyperdisk-only machine types.
HYPERDISK_ONLY_MACHINE_TYPE_PREFIXES = {"a3": (A3_ULTRA_PREFIX,)}

# GKE GPU types that select a Hyperdisk-only machine series: A4 for
# nvidia-b200, A4X for nvidia-gb200, A4X Max for nvidia-gb300, A5X for
# nvidia-vr200, A3 Ultra for nvidia-h200-141gb, and G4 for
# nvidia-rtx-pro-6000.
HYPERDISK_ONLY_GPU_TYPES = frozenset(
    {
        "nvidia-b200",
        "nvidia-gb200",
        "nvidia-gb300",
        "nvidia-h200-141gb",
        "nvidia-rtx-pro-6000",
        "nvidia-vr200",
    }
)

# GKE TPU types that select a Hyperdisk-only machine series: TPU v6e for
# tpu-v6e-slice and TPU7x for tpu7x.
HYPERDISK_ONLY_TPU_TYPES = frozenset({"tpu-v6e-slice", "tpu7x"})


def machine_family(priority: Mapping[str, Any]) -> str:
    """Returns the machine family that a priority rung selects.

    Args:
        priority: ComputeClass spec.priorities entry.

    Returns:
        The lowercase machine family, or an empty string when unspecified.
    """
    family = report_text(priority.get("machineFamily") or "").lower()
    if family:
        return family
    machine_type = report_text(priority.get("machineType") or "").lower()
    # Derive the family from the machine type prefix, for example
    # n4 from n4-standard-8.
    return machine_type.split("-", 1)[0] if machine_type else ""


def machine_label(priority: Mapping[str, Any]) -> str:
    """Returns a human-readable machine selector of a priority rung.

    Args:
        priority: ComputeClass spec.priorities entry.

    Returns:
        The machine type, machine family, or node pool names of the rung.
    """
    for key in ("machineType", "machineFamily"):
        if priority.get(key):
            return report_text(priority[key])
    node_pools = priority.get("nodepools")
    if isinstance(node_pools, list) and node_pools:
        return report_text(
            "node pools " + ", ".join(str(pool) for pool in node_pools)
        )
    return "unspecified hardware"


def selects_hyperdisk_only_series(
    priority: Mapping[str, Any], family: str, context: str
) -> bool:
    """Returns whether a rung selects a machine series without Persistent Disk.

    Args:
        priority: ComputeClass spec.priorities entry.
        family: Machine family of the rung.
        context: Location of the rung for error messages.

    Returns:
        True when the rung selects a Hyperdisk-only machine series or
        machine type.

    Raises:
        PreflightError: If the gpu or tpu field is not a mapping.
    """
    machine_type = report_text(priority.get("machineType") or "").lower()
    # Series such as a3 mix Hyperdisk-only machine types with types
    # that support Persistent Disk, so check the machine type prefix.
    for prefix in HYPERDISK_ONLY_MACHINE_TYPE_PREFIXES.get(family, ()):
        if machine_type == prefix or machine_type.startswith(f"{prefix}-"):
            return True
    # Some GPU and TPU types select a Hyperdisk-only series even when
    # the rung omits machineFamily and machineType.
    gpu = as_mapping(priority.get("gpu"), f"{context}.gpu")
    gpu_type = report_text(gpu.get("type") or "").lower()
    tpu = as_mapping(priority.get("tpu"), f"{context}.tpu")
    tpu_type = report_text(tpu.get("type") or "").lower()
    return (
        gpu_type in HYPERDISK_ONLY_GPU_TYPES
        or tpu_type in HYPERDISK_ONLY_TPU_TYPES
        or family in HYPERDISK_ONLY_FAMILIES
        or machine_type.endswith(BARE_METAL_SUFFIX)
    )


def effective_boot_disk_type(
    family: str,
    configured: str,
    hyperdisk_only: bool,
    uses_storage_pools: bool = False,
) -> tuple[str, bool]:
    """Returns the boot disk type that GKE provisions for a rung.

    Args:
        family: Machine family, or an empty string when unspecified.
        configured: bootDiskType from the manifest, or an empty string.
        hyperdisk_only: Whether the rung selects a Hyperdisk-only machine
            series or machine type.
        uses_storage_pools: Whether the rung sets bootDiskStoragePools.

    Returns:
        A tuple of the effective disk type and whether it is a worst-case
        assumption for unspecified hardware.
    """
    # Hyperdisk-only series cannot use Persistent Disk boot disks,
    # so size them as Hyperdisk Balanced even when the manifest
    # configures a Persistent Disk type.
    if hyperdisk_only:
        return HDB, False
    if configured:
        return configured, False
    # Hyperdisk Storage Pools hold only Hyperdisk volumes, and the boot
    # disk type defaults to the disk type of the pool, so size the boot
    # disk as Hyperdisk Balanced.
    if uses_storage_pools:
        return HDB, False
    # Rungs without a machine family can land on a Hyperdisk-only
    # series, so assume Hyperdisk Balanced as the worst case.
    if not family:
        return HDB, True
    return PD_BALANCED, False


def bounded_int(
    value: Any, context: str, valid_range: tuple[int, int]
) -> int | None:
    """Returns an optional integer field that must fall within a range.

    Args:
        value: Parsed YAML or JSON value, or None when the field is unset.
        context: Location of the value for error messages.
        valid_range: Smallest and largest accepted values.

    Returns:
        The integer, or None when the field is unset.

    Raises:
        PreflightError: If value is not an unquoted integer within
            valid_range.
    """
    # An explicit null means the same as an omitted field.
    if value is None:
        return None
    minimum, maximum = valid_range
    number = as_int(value, context, minimum=minimum)
    if number > maximum:
        raise PreflightError(f"{context} must be at most {maximum}.")
    return number


def parse_rung(index: int, priority: Mapping[str, Any], context: str) -> Rung:
    """Parses the storage configuration of one ComputeClass priority rung.

    Args:
        index: One-based position of the rung.
        priority: ComputeClass spec.priorities entry.
        context: Location of the rung for error messages.

    Returns:
        The parsed rung.

    Raises:
        PreflightError: If bootDiskType is not a value of the ComputeClass
            enum, bootDiskSize is not an unquoted integer of at least
            MIN_BOOT_DISK_GB, bootDiskProvisionedIops or
            bootDiskProvisionedThroughput is outside its range or set
            without bootDiskType: hyperdisk-balanced, or
            bootDiskStoragePools is set with a Persistent Disk bootDiskType.
    """
    storage = as_mapping(priority.get("storage"), f"{context}.storage")
    family = machine_family(priority)
    configured = as_str(
        storage.get("bootDiskType"), f"{context}.storage.bootDiskType"
    )
    if configured and configured not in BOOT_DISK_TYPES:
        allowed = ", ".join(sorted(BOOT_DISK_TYPES))
        raise PreflightError(
            f"{context}.storage.bootDiskType must be one of {allowed}."
        )
    # An explicit null means the same as an omitted bootDiskSize.
    size = (
        DEFAULT_BOOT_DISK_GB
        if storage.get("bootDiskSize") is None
        else as_int(
            storage["bootDiskSize"],
            f"{context}.storage.bootDiskSize",
            minimum=MIN_BOOT_DISK_GB,
        )
    )
    iops = bounded_int(
        storage.get("bootDiskProvisionedIops"),
        f"{context}.storage.bootDiskProvisionedIops",
        BOOT_DISK_IOPS_RANGE,
    )
    throughput = bounded_int(
        storage.get("bootDiskProvisionedThroughput"),
        f"{context}.storage.bootDiskProvisionedThroughput",
        BOOT_DISK_THROUGHPUT_RANGE,
    )
    # The ComputeClass API accepts provisioned boot disk performance only
    # with an explicit hyperdisk-balanced boot disk type, so reject other
    # combinations instead of guessing.
    if (iops is not None or throughput is not None) and configured != HDB:
        raise PreflightError(
            f"{context}.storage sets bootDiskProvisionedIops or "
            "bootDiskProvisionedThroughput, which require bootDiskType: "
            f"{HDB}."
        )
    uses_storage_pools = bool(
        as_list(
            storage.get("bootDiskStoragePools"),
            f"{context}.storage.bootDiskStoragePools",
        )
    )
    # A set bootDiskType must match the Hyperdisk type of the pools, and
    # hyperdisk-balanced is the only Hyperdisk value of the enum.
    if uses_storage_pools and configured and configured != HDB:
        raise PreflightError(
            f"{context}.storage sets bootDiskStoragePools, which require "
            f"bootDiskType: {HDB} or no bootDiskType."
        )
    boot_disk_type, assumed = effective_boot_disk_type(
        family,
        configured,
        selects_hyperdisk_only_series(priority, family, context),
        uses_storage_pools,
    )
    return Rung(
        index=index,
        machine_label=machine_label(priority),
        boot_disk_type=boot_disk_type,
        boot_disk_size_gb=size,
        assumed=assumed,
        boot_disk_iops=iops,
        boot_disk_throughput_mibps=throughput,
        uses_storage_pools=uses_storage_pools,
        uses_node_pools=bool(priority.get("nodepools")),
    )


def parse_compute_class(obj: Mapping[str, Any]) -> ComputeClassSpec:
    """Parses a cloud.google.com/v1 ComputeClass.

    Args:
        obj: ComputeClass object.

    Returns:
        The parsed priority ladder.

    Raises:
        PreflightError: If the ComputeClass has no valid priorities.
    """
    name = object_name(obj)
    context = f"ComputeClass {name}"
    spec = as_mapping(obj.get("spec"), f"{context} spec")
    priorities = as_list(spec.get("priorities"), f"{context} spec.priorities")
    if not priorities:
        raise PreflightError(f"{context} has no spec.priorities entries.")
    rungs = tuple(
        parse_rung(
            index,
            as_mapping(priority, f"{context} priority {index}"),
            f"{context} priority {index}",
        )
        for index, priority in enumerate(priorities, start=1)
    )
    return ComputeClassSpec(name=name, rungs=rungs)
