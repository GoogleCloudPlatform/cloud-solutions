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

"""Scale-out plan types and parsing."""

from __future__ import annotations

import collections
import dataclasses
import re
from collections.abc import Mapping
from typing import Any

from preflight.models import (
    DEFAULT_HEADROOM_PERCENT,
    DEFAULT_NAMESPACE,
    NAMESPACE_RULE,
    PERSISTENT_VOLUME_CLAIM_KIND,
    STATEFUL_SET_KIND,
    PreflightError,
)
from preflight.values import (
    as_int,
    as_list,
    as_mapping,
    as_number,
    as_str,
    kubernetes_name,
)

# Cap the headroom to reject implausible values that inflate
# QIRs.
MAX_HEADROOM_PERCENT = 500.0

# Strict patterns reject unexpected characters before the values
# reach gcloud commands and the QIR script. Project IDs have 6 to
# 30 characters and start with a letter.
PROJECT_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
REGION_PATTERN = re.compile(r"^[a-z]+-[a-z]+[0-9]+$")
# The first character must be a letter or digit so that spreadsheets do not
# evaluate the contact email column of the bulk QIR payload as a formula.
EMAIL_PATTERN = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$"
)
# Plan names appear in reports, script comments, and QIR justifications.
PLAN_NAME_PATTERN = re.compile(r"[^\W_][\w .:/()-]*")
PLAN_NAME_MAX_LENGTH = 100
DEFAULT_PLAN_NAME = "scale-out-plan"


@dataclasses.dataclass(frozen=True)
class ComputeClassTarget:
    """Scale-out target for one ComputeClass."""

    name: str
    target_nodes: int


@dataclasses.dataclass(frozen=True)
class WorkloadTarget:
    """Scale-out target for one StatefulSet or PersistentVolumeClaim.

    Attributes:
        kind: StatefulSet or PersistentVolumeClaim.
        name: Object name.
        namespace: Object namespace.
        target_replicas: Replica count override, or None for the manifest.
    """

    kind: str
    name: str
    namespace: str
    target_replicas: int | None

    @property
    def key(self) -> tuple[str, str, str]:
        """Returns the inventory key of the referenced workload."""
        return (self.kind, self.namespace, self.name)


@dataclasses.dataclass(frozen=True)
class ClusterPlan:
    """Scale-out targets for one GKE cluster."""

    name: str
    project_id: str
    region: str
    compute_classes: tuple[ComputeClassTarget, ...]
    workloads: tuple[WorkloadTarget, ...]


@dataclasses.dataclass(frozen=True)
class ScaleOutPlan:
    """Parsed scale-out plan."""

    name: str
    headroom_percent: float
    contact_email: str
    clusters: tuple[ClusterPlan, ...]

    def project_regions(self) -> list[tuple[str, str]]:
        """Returns the sorted unique project and region pairs of the plan."""
        return sorted({(c.project_id, c.region) for c in self.clusters})


@dataclasses.dataclass(frozen=True)
class PlanOverrides:
    """Command-line values that override scale-out plan fields."""

    project_id: str = ""
    region: str = ""
    headroom_percent: float | None = None
    contact_email: str = ""


def validate_project_region(project_id: str, region: str, context: str) -> None:
    """Validates the project ID and region of a cluster plan.

    Args:
        project_id: Google Cloud project ID.
        region: Google Cloud region.
        context: Location of the values for error messages.

    Raises:
        PreflightError: If a value is missing or malformed.
    """
    if not PROJECT_ID_PATTERN.fullmatch(project_id):
        raise PreflightError(
            f"{context} needs a valid projectId. Set it in the plan or pass "
            "--project-id."
        )
    if not REGION_PATTERN.fullmatch(region):
        raise PreflightError(
            f"{context} needs a valid region. Set it in the plan or pass "
            "--region."
        )


def parse_workload_targets(
    raw: Mapping[str, Any], field: str, kind: str, context: str
) -> list[WorkloadTarget]:
    """Parses statefulSets or persistentVolumeClaims plan entries.

    Args:
        raw: Cluster plan mapping.
        field: Plan field to read.
        kind: Kubernetes kind of the entries.
        context: Location of the cluster plan for error messages.

    Returns:
        The workload targets.

    Raises:
        PreflightError: If an entry is malformed.
    """
    targets = []
    for index, item in enumerate(as_list(raw.get(field), f"{context}.{field}")):
        entry_context = f"{context}.{field}[{index}]"
        entry = as_mapping(item, entry_context)
        name = kubernetes_name(entry.get("name"), f"{entry_context}.name")
        if not name:
            raise PreflightError(f"Set {entry_context}.name.")
        replicas = entry.get("targetReplicas")
        # A standalone PersistentVolumeClaim is one volume and has no
        # replica count to override.
        if replicas is not None and kind != STATEFUL_SET_KIND:
            raise PreflightError(
                f"{entry_context}.targetReplicas applies only to StatefulSets."
            )
        targets.append(
            WorkloadTarget(
                kind=kind,
                name=name,
                namespace=kubernetes_name(
                    entry.get("namespace"),
                    f"{entry_context}.namespace",
                    NAMESPACE_RULE,
                )
                or DEFAULT_NAMESPACE,
                target_replicas=(
                    None
                    if replicas is None
                    else as_int(replicas, f"{entry_context}.targetReplicas")
                ),
            )
        )
    return targets


def parse_cluster_plan(
    index: int,
    raw: Mapping[str, Any],
    plan_raw: Mapping[str, Any],
    overrides: PlanOverrides,
) -> ClusterPlan:
    """Parses one scaleOutPlan.clusters entry.

    Args:
        index: Zero-based position of the cluster in the plan.
        raw: Cluster plan mapping.
        plan_raw: Plan mapping with plan-level defaults.
        overrides: Command-line overrides.

    Returns:
        The cluster plan.

    Raises:
        PreflightError: If the cluster plan is malformed.
    """
    context = f"scaleOutPlan.clusters[{index}]"
    # Command-line overrides take precedence over the cluster entry,
    # which takes precedence over plan-level defaults.
    project_id = (
        overrides.project_id
        or as_str(raw.get("projectId"), f"{context}.projectId")
        or as_str(plan_raw.get("projectId"), "scaleOutPlan.projectId")
    )
    region = (
        overrides.region
        or as_str(raw.get("region"), f"{context}.region")
        or as_str(plan_raw.get("region"), "scaleOutPlan.region")
    )
    validate_project_region(project_id, region, context)
    compute_classes = []
    for position, item in enumerate(
        as_list(raw.get("computeClasses"), f"{context}.computeClasses")
    ):
        entry_context = f"{context}.computeClasses[{position}]"
        entry = as_mapping(item, entry_context)
        # The manifests must define the ComputeClass, so its name follows the
        # object name rule. Built-in ComputeClasses, such as Scale-Out, have
        # no manifest that sets their boot disks.
        name = kubernetes_name(entry.get("name"), f"{entry_context}.name")
        if not name:
            raise PreflightError(f"Set {entry_context}.name.")
        target_nodes = as_int(
            entry.get("targetNodes"), f"{entry_context}.targetNodes"
        )
        compute_classes.append(ComputeClassTarget(name, target_nodes))
    workloads = parse_workload_targets(
        raw, "statefulSets", STATEFUL_SET_KIND, context
    ) + parse_workload_targets(
        raw, "persistentVolumeClaims", PERSISTENT_VOLUME_CLAIM_KIND, context
    )
    # A repeated target would add its demand twice, so require one entry with
    # the peak count instead.
    repeated = [
        target
        for target, count in collections.Counter(
            [f"ComputeClass {target.name}" for target in compute_classes]
            + [
                f"{target.kind} {target.namespace}/{target.name}"
                for target in workloads
            ]
        ).items()
        if count > 1
    ]
    if repeated:
        raise PreflightError(
            f"{context} lists {repeated[0]} more than once. List each target "
            "once with its peak count."
        )
    if not compute_classes and not workloads:
        raise PreflightError(
            f"{context} must list computeClasses, statefulSets, or "
            "persistentVolumeClaims."
        )
    return ClusterPlan(
        name=kubernetes_name(raw.get("name"), f"{context}.name")
        or f"cluster-{index}",
        project_id=project_id,
        region=region,
        compute_classes=tuple(compute_classes),
        workloads=tuple(workloads),
    )


def plan_name(raw: Mapping[str, Any]) -> str:
    """Returns the validated scaleOutPlan name.

    Args:
        raw: scaleOutPlan mapping.

    Returns:
        The plan name, or DEFAULT_PLAN_NAME when the plan does not set one.

    Raises:
        PreflightError: If the name does not start with a letter or digit,
            contains characters other than letters, digits, spaces, and
            . _ : / ( ) -, or exceeds PLAN_NAME_MAX_LENGTH characters.
    """
    name = as_str(raw.get("name"), "scaleOutPlan.name") or DEFAULT_PLAN_NAME
    too_long = len(name) > PLAN_NAME_MAX_LENGTH
    if too_long or not PLAN_NAME_PATTERN.fullmatch(name):
        raise PreflightError(
            "scaleOutPlan.name must start with a letter or digit, contain "
            "only letters, digits, spaces, and the characters . _ : / ( ) -, "
            f"and have at most {PLAN_NAME_MAX_LENGTH} characters."
        )
    return name


def parse_plan(
    raw: Mapping[str, Any], overrides: PlanOverrides
) -> ScaleOutPlan:
    """Parses and validates a scaleOutPlan mapping.

    Args:
        raw: scaleOutPlan mapping.
        overrides: Command-line overrides.

    Returns:
        The scale-out plan.

    Raises:
        PreflightError: If the plan is malformed.
    """
    if overrides.headroom_percent is not None:
        headroom = overrides.headroom_percent
    else:
        headroom = as_number(
            raw.get("headroomPercent", DEFAULT_HEADROOM_PERCENT),
            "scaleOutPlan.headroomPercent",
        )
    if not 0 <= headroom <= MAX_HEADROOM_PERCENT:
        raise PreflightError(
            f"The safety headroom must be between 0 and "
            f"{MAX_HEADROOM_PERCENT:g} percent."
        )
    contact_email = overrides.contact_email or as_str(
        raw.get("contactEmail"), "scaleOutPlan.contactEmail"
    )
    if contact_email and not EMAIL_PATTERN.fullmatch(contact_email):
        raise PreflightError(
            "Invalid contact email. Use an address that starts with a letter "
            "or digit, such as platform-team@example.com."
        )
    clusters = as_list(raw.get("clusters"), "scaleOutPlan.clusters")
    if not clusters:
        raise PreflightError("scaleOutPlan.clusters must list a cluster.")
    return ScaleOutPlan(
        name=plan_name(raw),
        headroom_percent=headroom,
        contact_email=contact_email,
        clusters=tuple(
            parse_cluster_plan(
                index,
                as_mapping(item, f"scaleOutPlan.clusters[{index}]"),
                raw,
                overrides,
            )
            for index, item in enumerate(clusters)
        ),
    )
