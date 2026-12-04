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

"""Shared constants and core value types.

The module defines the tool constants, errors, severities, quota metrics,
and findings that the other pre-flight modules share.
"""

from __future__ import annotations

import dataclasses
import enum
import re
from typing import Any

TOOL_NAME = "hyperdisk_preflight"
TOOL_VERSION = "1.0.0"
# Distinct exit codes separate a passing plan (0), a plan that fails
# a validator (1), and a run that stops on an input or discovery
# error (2).
EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_ERROR = 2

COMPUTE_SERVICE = "compute.googleapis.com"

DEFAULT_NAMESPACE = "default"

COMPUTE_CLASS_KIND = "ComputeClass"
STORAGE_CLASS_KIND = "StorageClass"
VOLUME_ATTRIBUTES_CLASS_KIND = "VolumeAttributesClass"

STATEFUL_SET_KIND = "StatefulSet"
PERSISTENT_VOLUME_CLAIM_KIND = "PersistentVolumeClaim"
# Limit source of a capacity check that assumes the ceiling because the
# quota source did not report HDB_TOTAL_GB.
LIMIT_SOURCE_ASSUMED = "assumed"

DEFAULT_HEADROOM_PERCENT = 20.0

# Commonly observed regional Hyperdisk Balanced capacity limit, which the CLI
# also assumes when no quota source reports one: 80 TiB = 81,920 GB.
DEFAULT_HDB_CEILING_GB = 80 * 1024
# The same ceiling in TiB, for messages and titles.
DEFAULT_HDB_CEILING_TIB = DEFAULT_HDB_CEILING_GB // 1024

MIB_BYTES = 2**20

HDB = "hyperdisk-balanced"
HDB_HA = "hyperdisk-balanced-high-availability"
DYNAMIC = "dynamic"
PD_BALANCED = "pd-balanced"
PD_SSD = "pd-ssd"
PD_STANDARD = "pd-standard"
# Hyperdisk Balanced High Availability volumes consume twice their size of
# capacity quota. Their IOPS and throughput above the baseline count once.
HDB_CAPACITY_MULTIPLIERS = {HDB: 1, HDB_HA: 2}

PD_CSI_PROVISIONER = "pd.csi.storage.gke.io"

# Prefix of the Cloud Quotas preference IDs that the QIR script creates or
# updates. It matches the default Terraform resource_prefix and stays short so
# that the longest ID, with the longest quota name and region name, fits the
# 63-character resource ID length that Google API guidance (AIP-122)
# recommends. Cloud Quotas documents only that the ID is unique in its parent.
PREFERENCE_ID_PREFIX = "hd-preflight"


class PreflightError(Exception):
    """Raised for invalid inputs or failed read-only discovery commands."""


class Severity(enum.IntEnum):
    """Ordered finding severities. Higher values are more severe."""

    PASS = 0
    INFO = 1
    WARN = 2
    FAIL = 3


@dataclasses.dataclass(frozen=True)
class NameRule:
    """Syntax rule for Kubernetes names and label values.

    Attributes:
        pattern: Pattern that the whole value must match.
        max_length: Maximum number of characters.
        allowed: Description of the allowed characters for error messages.
    """

    pattern: re.Pattern[str]
    max_length: int
    allowed: str


# Kubernetes object names are DNS-1123 subdomains, and namespaces are DNS-1123
# labels.
OBJECT_NAME_RULE = NameRule(
    pattern=re.compile(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?"),
    max_length=253,
    allowed="lowercase letters, digits, hyphens, and periods",
)
NAMESPACE_RULE = NameRule(
    pattern=re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?"),
    max_length=63,
    allowed="lowercase letters, digits, and hyphens",
)


@dataclasses.dataclass(frozen=True)
class QuotaMetric:
    """Regional Hyperdisk Balanced quota metric metadata.

    Attributes:
        key: Short identifier of the demand dimension.
        metric: Metric name in `gcloud compute regions describe` output.
        quota_id: Cloud Quotas quota ID for quota preference requests.
        zonal_quota_id: Cloud Quotas quota ID of the matching zonal quota.
        unit: Unit of the limit, usage, and demand values.
        rounding: Increment that quota increase requests round up to.
        label: Human-readable metric name.
    """

    key: str
    metric: str
    quota_id: str
    zonal_quota_id: str
    unit: str
    rounding: int
    label: str


CAPACITY = QuotaMetric(
    key="capacity",
    metric="HDB_TOTAL_GB",
    quota_id="HDB-TOTAL-GB-per-project-region",
    zonal_quota_id="HDB-TOTAL-GB-per-project-zone",
    unit="GB",
    rounding=1024,
    label="Hyperdisk Balanced capacity",
)
IOPS = QuotaMetric(
    key="iops",
    metric="HDB_TOTAL_IOPS",
    quota_id="HDB-TOTAL-IOPS-per-project-region",
    zonal_quota_id="HDB-TOTAL-IOPS-per-project-zone",
    unit="IOPS",
    rounding=10000,
    label="Hyperdisk Balanced provisioned IOPS",
)
THROUGHPUT = QuotaMetric(
    key="throughput",
    metric="HDB_TOTAL_THROUGHPUT",
    quota_id="HDB-TOTAL-THROUGHPUT-per-project-region",
    zonal_quota_id="HDB-TOTAL-THROUGHPUT-per-project-zone",
    unit="MiB/s",
    rounding=1000,
    label="Hyperdisk Balanced provisioned throughput",
)
QUOTA_METRICS = (CAPACITY, IOPS, THROUGHPUT)
# Accept the informal HYPERDISK_BALANCED_GB name for the capacity metric.
METRIC_ALIASES = {"HYPERDISK_BALANCED_GB": CAPACITY.metric}


@dataclasses.dataclass(frozen=True)
class DiskDemand:
    """Quota-counted Hyperdisk Balanced demand.

    Attributes:
        capacity_gb: Capacity that counts against HDB_TOTAL_GB.
        iops: Provisioned IOPS above the free per-volume baseline.
        throughput_mibps: Provisioned throughput above the free baseline.
        provisioned_gib: Provisioned volume size, without the quota
            multiplier of Hyperdisk Balanced High Availability.
        provisioned_iops: Provisioned IOPS, including the baseline.
        provisioned_throughput_mibps: Provisioned throughput, including
            the baseline.
    """

    capacity_gb: int = 0
    iops: int = 0
    throughput_mibps: int = 0
    provisioned_gib: int = 0
    provisioned_iops: int = 0
    provisioned_throughput_mibps: int = 0

    def __add__(self, other: DiskDemand) -> DiskDemand:
        return DiskDemand(
            capacity_gb=self.capacity_gb + other.capacity_gb,
            iops=self.iops + other.iops,
            throughput_mibps=self.throughput_mibps + other.throughput_mibps,
            provisioned_gib=self.provisioned_gib + other.provisioned_gib,
            provisioned_iops=self.provisioned_iops + other.provisioned_iops,
            provisioned_throughput_mibps=(
                self.provisioned_throughput_mibps
                + other.provisioned_throughput_mibps
            ),
        )

    def scaled(self, factor: int) -> DiskDemand:
        """Returns the demand multiplied by a node or replica count.

        Args:
            factor: Number of nodes or volume replicas.

        Returns:
            The scaled demand.
        """
        return DiskDemand(
            capacity_gb=self.capacity_gb * factor,
            iops=self.iops * factor,
            throughput_mibps=self.throughput_mibps * factor,
            provisioned_gib=self.provisioned_gib * factor,
            provisioned_iops=self.provisioned_iops * factor,
            provisioned_throughput_mibps=(
                self.provisioned_throughput_mibps * factor
            ),
        )

    def value(self, metric: QuotaMetric) -> int:
        """Returns the demand for one quota metric.

        Args:
            metric: Quota metric to read.

        Returns:
            The demand in the unit of the metric.
        """
        values = {
            CAPACITY.key: self.capacity_gb,
            IOPS.key: self.iops,
            THROUGHPUT.key: self.throughput_mibps,
        }
        return values[metric.key]

    def to_dict(self) -> dict[str, int]:
        """Returns a JSON-serializable representation of the demand."""
        return {
            "capacityGb": self.capacity_gb,
            "iops": self.iops,
            "throughputMibps": self.throughput_mibps,
        }


@dataclasses.dataclass(frozen=True)
class Assumption:
    """Sizing assumption that the report discloses."""

    severity: Severity
    scope: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Returns a JSON-serializable representation of the assumption."""
        return {
            "severity": self.severity.name,
            "scope": self.scope,
            "message": self.message,
        }


@dataclasses.dataclass(frozen=True)
class Finding:
    """Validator finding.

    Attributes:
        rule_id: Stable rule identifier.
        severity: Finding severity.
        scope: Project and region, or workload claim, in scope.
        message: Description of the result.
        recommendation: Remediation guidance, if any.
    """

    rule_id: str
    severity: Severity
    scope: str
    message: str
    recommendation: str = ""

    def to_dict(self) -> dict[str, str]:
        """Returns a JSON-serializable representation of the finding."""
        return {
            "ruleId": self.rule_id,
            "severity": self.severity.name,
            "scope": self.scope,
            "message": self.message,
            "recommendation": self.recommendation,
        }


# Ordered QIR fields as (JSON report key, bulk CSV column) pairs. The JSON
# report and the CSV payload both derive their fields from this tuple, so the
# two formats cannot drift apart.
QIR_FIELDS = (
    ("projectId", "project_id"),
    ("region", "region"),
    ("service", "service"),
    ("quotaId", "quota_id"),
    ("dimensions", "dimensions"),
    ("unit", "unit"),
    ("currentLimit", "current_limit"),
    ("currentUsage", "current_usage"),
    ("projectedUsage", "projected_usage"),
    ("preferredValue", "preferred_value"),
    ("preferenceId", "preference_id"),
    ("contactEmail", "contact_email"),
    ("justification", "justification"),
)


@dataclasses.dataclass(frozen=True)
class QuotaRequest:
    """Quota increase request (QIR) for one regional quota."""

    project_id: str
    region: str
    metric: QuotaMetric
    current_limit: float
    current_usage: float
    projected_usage: int
    preferred_value: int
    justification: str

    @property
    def preference_id(self) -> str:
        """Returns a deterministic Cloud Quotas preference ID."""
        # Derive the ID from the quota and region so that a rerun updates
        # the same preference instead of filing a duplicate request.
        quota_name = self.metric.quota_id.split("-per-", 1)[0].lower()
        return f"{PREFERENCE_ID_PREFIX}-{quota_name}-{self.region}"

    @property
    def dimensions(self) -> str:
        """Returns the Cloud Quotas dimensions of the regional quota."""
        return f"region={self.region}"

    def field_values(self, contact_email: str) -> tuple[Any, ...]:
        """Returns the request field values in QIR_FIELDS order.

        Args:
            contact_email: Contact email for the request, if any.

        Returns:
            The field values.
        """
        return (
            self.project_id,
            self.region,
            COMPUTE_SERVICE,
            self.metric.quota_id,
            self.dimensions,
            self.metric.unit,
            self.current_limit,
            self.current_usage,
            self.projected_usage,
            self.preferred_value,
            self.preference_id,
            contact_email,
            self.justification,
        )

    def to_dict(self, contact_email: str) -> dict[str, Any]:
        """Returns a JSON-serializable representation of the request.

        Args:
            contact_email: Contact email for the request, if any.

        Returns:
            The request fields keyed by their JSON report keys.
        """
        # strict=True fails fast if a field is added to only one of the two
        # definitions.
        return dict(
            zip(
                (key for key, _ in QIR_FIELDS),
                self.field_values(contact_email),
                strict=True,
            )
        )


@dataclasses.dataclass
class ValidatorResult:
    """Findings and quota increase requests that one validator returns."""

    findings: list[Finding] = dataclasses.field(default_factory=list)
    quota_requests: list[QuotaRequest] = dataclasses.field(default_factory=list)
