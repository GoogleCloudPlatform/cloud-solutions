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

"""Read-only discovery of live regional and zonal quota with the gcloud CLI."""

from __future__ import annotations

import dataclasses
import json
import logging
import math
import shlex
import subprocess
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from preflight.models import (
    COMPUTE_SERVICE,
    HDB,
    HDB_CAPACITY_MULTIPLIERS,
    QUOTA_METRICS,
    DiskDemand,
    PreflightError,
    QuotaMetric,
)
from preflight.quotas import (
    ZONAL_METRICS,
    QuotaValue,
    RegionQuota,
    ZonalQuota,
    parse_region_document,
)
from preflight.sizing import hyperdisk_volume_demand
from preflight.values import (
    as_list,
    as_mapping,
    basename,
    checked_quota_value,
    excerpt,
    single_line,
)

LOGGER = logging.getLogger(__name__)

GCLOUD_TIMEOUT_SECONDS = 120

# Longest gcloud error summary that discovery errors repeat.
MAX_GCLOUD_ERROR_LENGTH = 300

# Source label of the quota values that Cloud Quotas and the Hyperdisk
# Balanced disk inventory supply.
CLOUD_QUOTAS_SOURCE = "cloud quotas and disks list"

# Cloud Quotas quota IDs that the CLI reads. Parsing only these quotas keeps
# malformed entries of unrelated Compute Engine quotas from failing the run.
HDB_QUOTA_IDS = frozenset(
    quota_id
    for metric in QUOTA_METRICS
    for quota_id in (metric.quota_id, metric.zonal_quota_id)
)

GcloudRunner = Callable[[Sequence[str]], Any]


@dataclasses.dataclass(frozen=True)
class QuotaLimit:
    """One dimensionsInfos entry of a Cloud Quotas QuotaInfo.

    Attributes:
        dimensions: Region or zone that the entry overrides. The entry
            without dimensions holds the default limit.
        locations: Regions or zones where the limit applies.
        limit: Quota limit. A negative value means unlimited.
    """

    dimensions: Mapping[str, str]
    locations: tuple[str, ...]
    limit: float


# Cloud Quotas limits of one project keyed by quota ID.
QuotaLimits = Mapping[str, Sequence[QuotaLimit]]


def gcloud_error_summary(stderr: str | None) -> str:
    """Returns the first line of gcloud error output, bounded in length.

    gcloud prints a one-line summary followed by details such as
    console URLs and error metadata, which discovery errors omit.

    Args:
        stderr: Standard error of the failed gcloud command.

    Returns:
        The first non-empty line, truncated to MAX_GCLOUD_ERROR_LENGTH
        characters with an ellipsis, or a placeholder when empty.
    """
    lines = [line for line in (stderr or "").splitlines() if line.strip()]
    if not lines:
        return "no error output"
    summary = single_line(lines[0])
    if len(summary) > MAX_GCLOUD_ERROR_LENGTH:
        summary = summary[:MAX_GCLOUD_ERROR_LENGTH] + "..."
    return summary


def run_gcloud_json(args: Sequence[str]) -> Any:
    """Runs a read-only gcloud command and parses its JSON output.

    Args:
        args: gcloud arguments without the leading gcloud.

    Returns:
        The parsed JSON output.

    Raises:
        PreflightError: If gcloud is missing, fails, times out, or returns
            invalid JSON.
    """
    # Force machine-readable output and disable interactive prompts so that
    # discovery never blocks waiting for input.
    command = ["gcloud", *args, "--format=json", "--quiet"]
    LOGGER.debug("Running %s", shlex.join(command))
    try:
        completed = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=GCLOUD_TIMEOUT_SECONDS,
        )
    except OSError as error:
        raise PreflightError(
            "Cannot run the gcloud CLI. Confirm that it is installed and on "
            f"PATH: {error}"
        ) from error
    except subprocess.CalledProcessError as error:
        raise PreflightError(
            f"{shlex.join(command)} failed: "
            f"{gcloud_error_summary(error.stderr)}"
        ) from error
    except subprocess.TimeoutExpired as error:
        raise PreflightError(f"{shlex.join(command)} timed out.") from error
    try:
        # Parse empty output as JSON null so that the callers' shape checks,
        # rather than the JSON parser, decide whether it is acceptable.
        return json.loads(completed.stdout or "null")
    except json.JSONDecodeError as error:
        raise PreflightError(
            f"{shlex.join(command)} returned invalid JSON."
        ) from error


def parse_quota_limit(quota_id: str, index: int, item: Any) -> QuotaLimit:
    """Parses one dimensionsInfos entry of a Cloud Quotas QuotaInfo.

    Args:
        quota_id: Quota ID of the QuotaInfo.
        index: Position of the entry in dimensionsInfos.
        item: dimensionsInfos entry.

    Returns:
        The limit. An entry without a value has a limit of 0.

    Raises:
        PreflightError: If the entry is malformed.
    """
    context = f"{quota_id} dimensionsInfos[{index}]"
    entry = as_mapping(item, context)
    dimensions = as_mapping(entry.get("dimensions"), f"{context} dimensions")
    value = as_mapping(entry.get("details"), f"{context} details").get("value")
    # The JSON form of the API omits int64 fields that hold the default 0,
    # and Cloud Quotas reports an unlimited quota as -1. Read a missing value
    # as 0 so that a zero override never falls back to a larger default.
    if value is None:
        LOGGER.warning(
            "Cloud Quotas reported no value for %s %s. Assumed a limit of 0.",
            quota_id,
            dict(dimensions) or "default",
        )
        value = "0"
    try:
        # Cloud Quotas returns int64 values as strings.
        limit = float(value)
    except (TypeError, ValueError) as error:
        raise PreflightError(
            f"Invalid quota value: {excerpt(value)}"
        ) from error
    locations = as_list(
        entry.get("applicableLocations"), f"{context} applicableLocations"
    )
    return QuotaLimit(
        dimensions={str(key): str(name) for key, name in dimensions.items()},
        locations=tuple(str(location) for location in locations),
        limit=checked_quota_value(limit, f"{quota_id} limit", is_limit=True),
    )


def index_quota_limits(infos: Any) -> dict[str, list[QuotaLimit]]:
    """Indexes the Hyperdisk Balanced limits of gcloud quotas info list output.

    Args:
        infos: gcloud quotas info list output.

    Returns:
        The limits of the Hyperdisk Balanced quotas keyed by quota ID.

    Raises:
        PreflightError: If the output or a Hyperdisk Balanced entry is
            malformed.
    """
    index: dict[str, list[QuotaLimit]] = {}
    for position, item in enumerate(as_list(infos, "quotas info list output")):
        info = as_mapping(item, f"quotas info list entry {position}")
        quota_id = str(info.get("quotaId") or "")
        if quota_id not in HDB_QUOTA_IDS:
            continue
        entries = as_list(
            info.get("dimensionsInfos"), f"{quota_id} dimensionsInfos"
        )
        index[quota_id] = [
            parse_quota_limit(quota_id, entry_index, entry)
            for entry_index, entry in enumerate(entries)
        ]
    # A renamed quota ID would otherwise only surface as unreported limits.
    if not index:
        LOGGER.warning(
            "Cloud Quotas returned none of the quota IDs %s.",
            ", ".join(sorted(HDB_QUOTA_IDS)),
        )
    return index


def default_limit(entries: Iterable[QuotaLimit], location: str) -> float | None:
    """Returns the default limit, an entry without dimensions, of a location.

    Cloud Quotas lists the regions or zones where a default entry applies in
    applicableLocations. An entry that lists the location wins over an entry
    without applicable locations, which applies to every location.

    Args:
        entries: Limits of one quota ID.
        location: Region or zone name. An empty name matches only the entries
            without applicable locations.

    Returns:
        The default limit, or None when no default entry applies.
    """
    applicable = [
        entry
        for entry in entries
        if not entry.dimensions
        and (location in entry.locations or not entry.locations)
    ]
    # False sorts first, so an entry that lists the location wins, and ties
    # keep the Cloud Quotas order.
    entry = min(applicable, key=lambda item: not item.locations, default=None)
    return entry.limit if entry else None


def regional_limit(
    limits: QuotaLimits, metric: QuotaMetric, region: str
) -> float | None:
    """Returns the regional limit of a metric from Cloud Quotas limits.

    Args:
        limits: Cloud Quotas limits of the project.
        metric: Quota metric.
        region: Region name.

    Returns:
        The region-specific limit, the default limit that applies to the
        region, or None when Cloud Quotas reports neither.
    """
    entries = limits.get(metric.quota_id, ())
    # A region-specific entry overrides the default.
    override = next(
        (
            entry.limit
            for entry in entries
            if entry.dimensions.get("region") == region
        ),
        None,
    )
    return override if override is not None else default_limit(entries, region)


def zonal_quota(
    limits: QuotaLimits,
    metric: QuotaMetric,
    region: str,
    zone_usage: Mapping[str, DiskDemand],
) -> ZonalQuota | None:
    """Returns the most constrained zonal limit and the busiest zone.

    Args:
        limits: Cloud Quotas limits of the project.
        metric: IOPS or throughput quota metric.
        region: Region name.
        zone_usage: Quota-counted usage keyed by zone.

    Returns:
        The zonal quota, or None when Cloud Quotas reports no zonal limit for
        the region.
    """
    entries = limits.get(metric.zonal_quota_id, ())
    prefix = f"{region}-"
    overrides = {
        entry.dimensions["zone"]: entry.limit
        for entry in entries
        if entry.dimensions.get("zone", "").startswith(prefix)
    }
    zones = sorted(
        {
            *overrides,
            *(
                location
                for entry in entries
                for location in entry.locations
                if location.startswith(prefix)
            ),
        }
    )
    candidates = [
        (zone, overrides.get(zone, default_limit(entries, zone)))
        for zone in zones
    ]
    # A default without applicable locations can cover zones that Cloud
    # Quotas does not list, so it stays a candidate.
    candidates.append(("", default_limit(entries, "")))
    known = [(zone, limit) for zone, limit in candidates if limit is not None]
    if not known:
        return None
    # The scale-out can land in any zone, so the smallest limit is the
    # conservative single-zone limit. Unlimited zones never constrain it, and
    # ties resolve to the first zone name for deterministic reports.
    zone, limit = min(
        known, key=lambda item: (math.inf if item[1] < 0 else item[1], item[0])
    )
    usage_zone, usage = min(
        ((name, demand.value(metric)) for name, demand in zone_usage.items()),
        key=lambda item: (-item[1], item[0]),
        default=("", 0),
    )
    return ZonalQuota(
        limit=limit,
        limit_source=(
            f"cloud quotas {zone} override"
            if zone in overrides
            else "cloud quotas default"
        ),
        zones=tuple(zones),
        usage=float(usage),
        usage_zone=usage_zone,
    )


def disk_number(disk: Mapping[str, Any], field: str) -> int | None:
    """Returns an integer field of a disks list entry.

    Args:
        disk: gcloud compute disks list entry.
        field: Field name, such as sizeGb.

    Returns:
        The value, or None when the entry omits the field.

    Raises:
        PreflightError: If the value is not an integer.
    """
    value = disk.get(field)
    if value is None:
        return None
    try:
        # Compute Engine returns int64 fields as strings. Converting through
        # str() also rejects fractional values instead of truncating them.
        return int(str(value))
    except ValueError as error:
        name = excerpt(disk.get("name"))
        raise PreflightError(f"Invalid {field} for disk {name}.") from error


def hyperdisk_usage(
    disks: Iterable[Any], region: str
) -> tuple[DiskDemand, dict[str, DiskDemand]]:
    """Sums the quota-counted usage of the Hyperdisk Balanced disks.

    Args:
        disks: gcloud compute disks list output.
        region: Region name.

    Returns:
        The usage of the region and the usage keyed by zone. A Hyperdisk
        Balanced High Availability disk counts once in the region and in full
        in each of its replica zones.

    Raises:
        PreflightError: If a disk entry is malformed.
    """
    total = DiskDemand()
    zones: dict[str, DiskDemand] = {}
    pooled = 0
    for item in disks:
        disk = as_mapping(item, "disks list entry")
        disk_type = basename(disk.get("type"))
        # The type~ filter is a regular expression, so the lookup skips types
        # that do not count against the Hyperdisk Balanced quotas.
        if disk_type not in HDB_CAPACITY_MULTIPLIERS:
            continue
        # Zonal disks report a zone such as us-central1-a, so drop the zone
        # suffix. Regional disks report their region directly.
        zone = basename(disk.get("zone"))
        disk_region = (
            zone.rsplit("-", 1)[0] if zone else basename(disk.get("region"))
        )
        if disk_region != region:
            continue
        if disk.get("storagePool"):
            pooled += 1
        # The volume demand applies the High Availability capacity multiplier
        # and counts only performance above the free per-volume baseline, as
        # the quota does. Missing performance fields use the defaults.
        usage = hyperdisk_volume_demand(
            disk_type,
            disk_number(disk, "sizeGb") or 0,
            disk_number(disk, "provisionedIops"),
            disk_number(disk, "provisionedThroughput"),
        )
        total += usage
        # Count a regional disk in full in both replica zones, because the
        # zonal split of its usage is unknown and either zone can be the
        # busiest one.
        disk_zones = (
            [zone]
            if zone
            else [
                basename(replica)
                for replica in as_list(disk.get("replicaZones"), "replicaZones")
            ]
        )
        for disk_zone in disk_zones:
            zones[disk_zone] = zones.get(disk_zone, DiskDemand()) + usage
    # Storage pools have their own quotas, and volumes in Advanced
    # performance pools include no baseline performance, so flag the
    # standalone-disk estimate.
    if pooled:
        LOGGER.warning(
            "Counted %d Hyperdisk Balanced disks in storage pools in %s as "
            "standalone disks. Confirm the usage in the Google Cloud console.",
            pooled,
            region,
        )
    return total, zones


def read_quota_limits(
    project_id: str, runner: GcloudRunner
) -> dict[str, list[QuotaLimit]] | None:
    """Reads the Hyperdisk Balanced limits of a project from Cloud Quotas.

    Args:
        project_id: Project ID.
        runner: Function that runs read-only gcloud commands.

    Returns:
        The limits keyed by quota ID, or None when Cloud Quotas cannot be
        read.
    """
    LOGGER.info("Reading the Cloud Quotas limits of %s", project_id)
    try:
        return index_quota_limits(
            runner(
                [
                    "quotas",
                    "info",
                    "list",
                    f"--service={COMPUTE_SERVICE}",
                    f"--project={project_id}",
                ]
            )
        )
    # Degrade instead of failing the run: build_quota_checks then assumes the
    # --assumed-hdb-limit-gb ceiling, and the validator reports
    # HDB-LIMIT-UNVERIFIED and unreported zonal limits.
    except PreflightError as error:
        LOGGER.warning("Cannot read the Cloud Quotas limits: %s", error)
        return None


def read_hyperdisk_disks(
    project_id: str, runner: GcloudRunner
) -> list[Any] | None:
    """Reads the Hyperdisk Balanced disk inventory of a project.

    gcloud compute disks list returns the disks of every zone and region of
    the project, so one call serves every region of the plan.

    Args:
        project_id: Project ID.
        runner: Function that runs read-only gcloud commands.

    Returns:
        The disks list output, or None when the disks cannot be read.
    """
    LOGGER.info("Reading the Hyperdisk Balanced disks of %s", project_id)
    try:
        return as_list(
            runner(
                [
                    "compute",
                    "disks",
                    "list",
                    f"--project={project_id}",
                    f"--filter=type~{HDB}",
                ]
            ),
            "disks list",
        )
    # Degrade as read_quota_limits does, because limits without usage cannot
    # produce a check.
    except PreflightError as error:
        LOGGER.warning("Cannot read the Hyperdisk Balanced disks: %s", error)
        return None


def fetch_region_quota(
    project_id: str,
    region: str,
    runner: GcloudRunner,
    limits: QuotaLimits | None,
    disks: Sequence[Any] | None,
) -> RegionQuota:
    """Reads the live regional and zonal quota of a project.

    Cloud Quotas limits fill the regional metrics that gcloud compute regions
    describe omits and supply the zonal IOPS and throughput limits. The
    Hyperdisk Balanced disk inventory supplies their usage.

    Args:
        project_id: Project ID.
        region: Region name.
        runner: Function that runs read-only gcloud commands.
        limits: Cloud Quotas limits of the project, or None when Cloud Quotas
            cannot be read.
        disks: Hyperdisk Balanced disk inventory of the project, or None when
            it cannot be read.

    Returns:
        The regional quota.

    Raises:
        PreflightError: If gcloud compute regions describe fails.
    """
    LOGGER.info("Reading regional quota of %s in %s", project_id, region)
    document = runner(
        ["compute", "regions", "describe", region, f"--project={project_id}"]
    )
    quota = parse_region_document(
        as_mapping(document, "regions describe output"), "regions describe"
    )
    # Key the quota by the requested project, because find_region_quota matches
    # on it even when the document carries no project.
    quota.project_id = project_id
    # Usage without limits, or limits without usage, cannot produce a check.
    if limits is None or disks is None:
        return quota
    try:
        total, zone_usage = hyperdisk_usage(disks, region)
    # Degrade as read_hyperdisk_disks does when a disk entry is malformed.
    except PreflightError as error:
        LOGGER.warning("Cannot read the Hyperdisk Balanced disks: %s", error)
        return quota
    for metric in QUOTA_METRICS:
        # regions describe reports the usage that the quota system counts, so
        # Cloud Quotas fills only the metrics that regions describe omits.
        if metric.metric in quota.metrics:
            continue
        limit = regional_limit(limits, metric, region)
        if limit is None:
            LOGGER.warning(
                "Cloud Quotas reported no %s limit for %s.",
                metric.quota_id,
                region,
            )
            continue
        quota.metrics[metric.metric] = QuotaValue(
            limit=limit,
            usage=float(total.value(metric)),
            source=CLOUD_QUOTAS_SOURCE,
        )
    for metric in ZONAL_METRICS:
        zonal = zonal_quota(limits, metric, region, zone_usage)
        if zonal is not None:
            quota.zonal[metric.metric] = zonal
    return quota


def fetch_live_quotas(
    project_regions: Iterable[tuple[str, str]], runner: GcloudRunner
) -> dict[tuple[str, str], RegionQuota]:
    """Reads the live regional and zonal quota of every project and region.

    Args:
        project_regions: Project ID and region pairs.
        runner: Function that runs read-only gcloud commands.

    Returns:
        Quotas keyed by project ID and region.

    Raises:
        PreflightError: If gcloud compute regions describe fails or returns
            unexpected output.
    """
    # Cloud Quotas and the disk inventory list every location of a project at
    # once, so read them once per project and reuse them for each region.
    sources: dict[
        str, tuple[dict[str, list[QuotaLimit]] | None, list[Any] | None]
    ] = {}
    quotas = {}
    for project_id, region in project_regions:
        if project_id not in sources:
            limits = read_quota_limits(project_id, runner)
            # Skip the disk inventory when the limits that it completes are
            # missing.
            disks = (
                None
                if limits is None
                else read_hyperdisk_disks(project_id, runner)
            )
            sources[project_id] = (limits, disks)
        quotas[(project_id, region)] = fetch_region_quota(
            project_id, region, runner, *sources[project_id]
        )
    return quotas
