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

"""Regional quota values, offline snapshots, and quota checks."""

from __future__ import annotations

import dataclasses
import json
import logging
import pathlib
import re
from collections.abc import Mapping, Sequence
from typing import Any

from preflight.inputs import InputBudget, read_input_text
from preflight.models import (
    CAPACITY,
    IOPS,
    LIMIT_SOURCE_ASSUMED,
    METRIC_ALIASES,
    QUOTA_METRICS,
    THROUGHPUT,
    DiskDemand,
    PreflightError,
    QuotaMetric,
)
from preflight.sizing import apply_headroom
from preflight.values import (
    as_list,
    as_mapping,
    as_number,
    checked_quota_value,
    excerpt,
    report_text,
)

LOGGER = logging.getLogger(__name__)

SELF_LINK_PATTERN = re.compile(r"/projects/([^/]+)/regions/([^/]+)$")

# Limit source of quota values that the quota source did not report.
LIMIT_SOURCE_NOT_REPORTED = "not reported"

# Metrics that the zonal performance check evaluates.
ZONAL_METRICS = (IOPS, THROUGHPUT)


@dataclasses.dataclass(frozen=True)
class QuotaValue:
    """Limit and usage of one regional quota metric.

    Attributes:
        limit: Quota limit. A negative value means unlimited.
        usage: Current usage.
        source: Origin of the value.
    """

    limit: float
    usage: float
    source: str


@dataclasses.dataclass(frozen=True)
class ZonalQuota:
    """Most constrained zonal limit and busiest zone of one quota metric.

    Attributes:
        limit: Smallest zonal limit across the zones of the region, a
            negative value for unlimited quota, or None when the quota
            source did not report zonal limits.
        limit_source: Origin of the limit.
        zones: Zones of the region that the quota source reported.
        usage: Current usage in the busiest zone.
        usage_zone: Busiest zone, or an empty string without usage.
    """

    limit: float | None
    limit_source: str
    zones: tuple[str, ...]
    usage: float
    usage_zone: str


ZONAL_NOT_REPORTED = ZonalQuota(None, LIMIT_SOURCE_NOT_REPORTED, (), 0.0, "")


@dataclasses.dataclass
class RegionQuota:
    """Regional quota metrics of one project, or of any project.

    Attributes:
        project_id: Project ID, or an empty string for every project.
        region: Region name.
        metrics: Regional quota values keyed by metric name.
        zonal: Zonal performance quota keyed by metric name. Only live
            discovery reports zonal quota.
    """

    project_id: str
    region: str
    metrics: dict[str, QuotaValue] = dataclasses.field(default_factory=dict)
    zonal: dict[str, ZonalQuota] = dataclasses.field(default_factory=dict)

    def to_document(self) -> dict[str, Any]:
        """Returns a quota snapshot document that load_quota_snapshots reads."""
        # Snapshot documents follow the regions describe format, which has no
        # zonal quota, so the document omits the zonal values.
        document: dict[str, Any] = {"region": self.region}
        if self.project_id:
            document["project"] = self.project_id
        document["quotas"] = [
            {
                "metric": metric,
                "limit": value.limit,
                "usage": value.usage,
                "source": value.source,
            }
            for metric, value in sorted(self.metrics.items())
        ]
        return document


@dataclasses.dataclass(frozen=True)
class QuotaCheck:
    """Comparison of projected usage against one regional quota.

    Attributes:
        project_id: Project ID.
        region: Region name.
        metric: Quota metric.
        limit: Quota limit, None when the quota source did not report it, or
            a negative value for unlimited quota.
        usage: Current usage.
        limit_source: Origin of the limit.
        raw_demand: Worst-case demand before the safety headroom.
        required: Worst-case demand including the safety headroom.
    """

    project_id: str
    region: str
    metric: QuotaMetric
    limit: float | None
    usage: float
    limit_source: str
    raw_demand: int
    required: int

    @property
    def projected_usage(self) -> float:
        """Returns current usage plus the required demand."""
        return self.usage + self.required

    @property
    def unlimited(self) -> bool:
        """Returns whether the quota is unlimited."""
        return self.limit is not None and self.limit < 0

    @property
    def exceeds_limit(self) -> bool:
        """Returns whether projected usage exceeds a finite limit."""
        if self.limit is None or self.unlimited:
            return False
        return self.projected_usage > self.limit

    @property
    def utilization_percent(self) -> float | None:
        """Returns projected usage as a percentage of a finite limit."""
        # A zero limit divides by zero, and a negative limit means unlimited.
        if self.limit is None or self.limit <= 0:
            return None
        return round(self.projected_usage / self.limit * 100, 1)

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable representation of the check."""
        return {
            "projectId": self.project_id,
            "region": self.region,
            "metric": self.metric.metric,
            "quotaId": self.metric.quota_id,
            "unit": self.metric.unit,
            "limit": self.limit,
            "limitSource": self.limit_source,
            "usage": self.usage,
            "rawDemand": self.raw_demand,
            "requiredDemand": self.required,
            "projectedUsage": self.projected_usage,
            "utilizationPercent": self.utilization_percent,
            "exceedsLimit": self.exceeds_limit,
        }


@dataclasses.dataclass(frozen=True)
class ZonalCheck(QuotaCheck):
    """Worst-case comparison of zonal usage against one zonal quota.

    The check assumes that all regional demand lands in one zone, the busiest
    zone, and compares it with the smallest zonal limit of the region.

    Attributes:
        zones: Zones of the region that the quota source reported.
        usage_zone: Busiest zone, or an empty string without usage.
    """

    zones: tuple[str, ...] = ()
    usage_zone: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable representation of the check."""
        return {
            **super().to_dict(),
            "quotaId": self.metric.zonal_quota_id,
            "zones": list(self.zones),
            "usageZone": self.usage_zone,
        }


def canonical_metric(name: Any) -> str:
    """Normalizes a quota metric name such as HDB-TOTAL-GB.

    Args:
        name: Metric name from a snapshot.

    Returns:
        The metric name in gcloud compute regions describe format.
    """
    normalized = str(name).strip().upper().replace("-", "_")
    return METRIC_ALIASES.get(normalized, normalized)


def parse_region_document(
    document: Mapping[str, Any], source: str
) -> RegionQuota:
    """Parses gcloud compute regions describe output or a snapshot document.

    The project comes from a project or projectId field, or from selfLink.
    Documents without a project apply to every project in the region.

    Args:
        document: Region document with a quotas list.
        source: Default source label of the quota values.

    Returns:
        The regional quota.

    Raises:
        PreflightError: If the document has no region or invalid quotas.
    """
    match = SELF_LINK_PATTERN.search(str(document.get("selfLink") or ""))
    project_id = str(
        document.get("project")
        or document.get("projectId")
        or (match.group(1) if match else "")
    )
    region = str(
        document.get("region")
        # Snapshots name the region in a region field, while gcloud compute
        # regions describe output names it in the name field.
        or document.get("name")
        or (match.group(2) if match else "")
    )
    if not region:
        raise PreflightError("A quota snapshot document has no region name.")
    quota = RegionQuota(project_id=project_id, region=region)
    label = excerpt(region)
    for index, item in enumerate(
        as_list(document.get("quotas"), f"Quotas of {label}")
    ):
        entry = as_mapping(item, f"Quota entry {index} of {label}")
        metric = canonical_metric(entry.get("metric", ""))
        quota.metrics[metric] = QuotaValue(
            limit=checked_quota_value(
                as_number(entry.get("limit"), f"{excerpt(metric)} limit"),
                f"{excerpt(metric)} limit",
                is_limit=True,
            ),
            usage=checked_quota_value(
                # Treat a missing usage as zero so that supplemental documents
                # can supply only a limit.
                as_number(entry.get("usage", 0), f"{excerpt(metric)} usage"),
                f"{excerpt(metric)} usage",
                is_limit=False,
            ),
            source=report_text(entry.get("source") or source),
        )
    return quota


def merge_region_quota(
    snapshots: dict[tuple[str, str], RegionQuota], quota: RegionQuota
) -> None:
    """Merges a regional quota into snapshots. Later values win.

    Args:
        snapshots: Quotas keyed by project ID and region.
        quota: Regional quota to merge.
    """
    key = (quota.project_id, quota.region)
    if key in snapshots:
        snapshots[key].metrics.update(quota.metrics)
        snapshots[key].zonal.update(quota.zonal)
    else:
        snapshots[key] = quota


def load_quota_snapshots(
    paths: Sequence[pathlib.Path],
    budget: InputBudget | None = None,
) -> dict[tuple[str, str], RegionQuota]:
    """Loads offline quota snapshot files.

    Each file holds one region document or a list of region documents.

    Args:
        paths: Snapshot files.
        budget: Running total of the input bytes of the run, if any.

    Returns:
        Quotas keyed by project ID and region. The project ID is empty for
        documents that apply to every project.

    Raises:
        PreflightError: If the CLI cannot read or parse a file.
    """
    snapshots: dict[tuple[str, str], RegionQuota] = {}
    for path in paths:
        text = read_input_text(path, budget)
        try:
            data = json.loads(text)
        # ValueError covers JSONDecodeError. Deeply nested input raises
        # RecursionError.
        except (ValueError, RecursionError) as error:
            raise PreflightError(f"Cannot parse {path}: {error}") from error
        documents = data if isinstance(data, list) else [data]
        LOGGER.debug("Loaded %d quota documents from %s", len(documents), path)
        for document in documents:
            merge_region_quota(
                snapshots,
                parse_region_document(
                    as_mapping(document, f"Quota snapshot in {path}"),
                    source=f"snapshot {path.name}",
                ),
            )
    return snapshots


def find_region_quota(
    snapshots: Mapping[tuple[str, str], RegionQuota],
    project_id: str,
    region: str,
) -> RegionQuota | None:
    """Returns the quota of a project and region.

    Project-specific values override values that apply to every project.

    Args:
        snapshots: Quotas keyed by project ID and region.
        project_id: Project ID.
        region: Region name.

    Returns:
        The merged regional quota, or None when no snapshot matches.
    """
    matches = [
        snapshots[key]
        # Merge the region-wide document first so that project-specific values
        # override it.
        for key in (("", region), (project_id, region))
        if key in snapshots
    ]
    if not matches:
        return None
    quota = RegionQuota(project_id=project_id, region=region)
    for match in matches:
        quota.metrics.update(match.metrics)
        quota.zonal.update(match.zonal)
    return quota


def build_quota_checks(
    totals: Mapping[tuple[str, str], DiskDemand],
    quotas: Mapping[tuple[str, str], RegionQuota],
    headroom_percent: float,
    assumed_hdb_limit_gb: int,
) -> list[QuotaCheck]:
    """Compares projected usage against every regional quota metric.

    Args:
        totals: Worst-case demand keyed by project ID and region.
        quotas: Regional quotas keyed by project ID and region.
        headroom_percent: Safety headroom percentage.
        assumed_hdb_limit_gb: Capacity limit for unreported HDB_TOTAL_GB.

    Returns:
        The quota checks in project, region, and metric order.
    """
    checks = []
    for (project_id, region), demand in sorted(totals.items()):
        quota = find_region_quota(quotas, project_id, region)
        for metric in QUOTA_METRICS:
            value = quota.metrics.get(metric.metric) if quota else None
            if value is not None:
                limit, usage, source = value.limit, value.usage, value.source
            # Still check capacity against the assumed ceiling, because
            # HDB_TOTAL_GB exhaustion is the failure that this pre-flight
            # guards against. The validator flags the assumed limit.
            elif metric is CAPACITY:
                limit, usage, source = (
                    float(assumed_hdb_limit_gb),
                    0.0,
                    LIMIT_SOURCE_ASSUMED,
                )
            # Leave unreported performance limits unset. The validator reports
            # them as INFO because zonal limits still apply.
            else:
                limit, usage, source = None, 0.0, LIMIT_SOURCE_NOT_REPORTED
            raw_demand = demand.value(metric)
            checks.append(
                QuotaCheck(
                    project_id=project_id,
                    region=region,
                    metric=metric,
                    limit=limit,
                    usage=usage,
                    limit_source=source,
                    raw_demand=raw_demand,
                    required=apply_headroom(raw_demand, headroom_percent),
                )
            )
    return checks


def build_zonal_checks(
    totals: Mapping[tuple[str, str], DiskDemand],
    quotas: Mapping[tuple[str, str], RegionQuota],
    headroom_percent: float,
) -> list[ZonalCheck]:
    """Compares worst-case single-zone usage against the zonal quotas.

    Args:
        totals: Worst-case demand keyed by project ID and region.
        quotas: Quotas keyed by project ID and region.
        headroom_percent: Safety headroom percentage.

    Returns:
        The zonal checks in project, region, and metric order.
    """
    checks = []
    for (project_id, region), demand in sorted(totals.items()):
        quota = find_region_quota(quotas, project_id, region)
        for metric in ZONAL_METRICS:
            zonal = (
                quota.zonal.get(metric.metric) if quota else None
            ) or ZONAL_NOT_REPORTED
            raw_demand = demand.value(metric)
            checks.append(
                ZonalCheck(
                    project_id=project_id,
                    region=region,
                    metric=metric,
                    limit=zonal.limit,
                    usage=zonal.usage,
                    limit_source=zonal.limit_source,
                    raw_demand=raw_demand,
                    required=apply_headroom(raw_demand, headroom_percent),
                    zones=zonal.zones,
                    usage_zone=zonal.usage_zone,
                )
            )
    return checks
