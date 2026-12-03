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

"""Builders, fakes, and paths that the preflight tests share."""

import pathlib
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from preflight.demand import aggregate_by_region, compute_demand
from preflight.plan import PlanOverrides, parse_plan
from preflight.quotas import (
    RegionQuota,
    ZonalQuota,
    build_quota_checks,
    build_zonal_checks,
    merge_region_quota,
    parse_region_document,
)
from preflight.registry import (
    PreflightContext,
    ValidatorOutcome,
    run_validators,
)
from preflight.storage import build_inventory
from preflight.validators import VALIDATORS

SCRIPT_DIR = pathlib.Path(__file__).resolve().parents[1]
SKILL_DIR = SCRIPT_DIR.parent
SCENARIO_DIR = SCRIPT_DIR.parents[3] / "terraform" / "scenarios"
OFFLINE_SNAPSHOT = SCENARIO_DIR / "offline-quota-snapshot.json"
TIMESTAMP = "2026-01-01T00:00:00Z"
ZONES = ("us-central1-a", "us-central1-b", "us-central1-c", "us-central1-f")
CUD_COMMENT = (
    "# IMPORTANT: Align machineFamily with your existing committed use "
    "discounts (CUDs) and reservations"
)


def compute_class(name: str, *priorities: Mapping[str, Any]) -> dict[str, Any]:
    """Returns a ComputeClass object with the given priorities."""
    return {
        "apiVersion": "cloud.google.com/v1",
        "kind": "ComputeClass",
        "metadata": {"name": name},
        "spec": {"priorities": list(priorities)},
    }


def rung(
    family: str,
    disk_type: str | None = None,
    size: int | str | None = None,
) -> dict[str, Any]:
    """Returns a ComputeClass priority rung."""
    priority: dict[str, Any] = {"machineFamily": family}
    storage: dict[str, Any] = {}
    if disk_type is not None:
        storage["bootDiskType"] = disk_type
    if size is not None:
        storage["bootDiskSize"] = size
    if storage:
        priority["storage"] = storage
    return priority


def storage_class(
    name: str, default: bool = False, **parameters: Any
) -> dict[str, Any]:
    """Returns a PD CSI StorageClass. Underscores in keys become hyphens."""
    metadata: dict[str, Any] = {"name": name}
    if default:
        metadata["annotations"] = {
            "storageclass.kubernetes.io/is-default-class": "true"
        }
    return {
        "apiVersion": "storage.k8s.io/v1",
        "kind": "StorageClass",
        "metadata": metadata,
        "provisioner": "pd.csi.storage.gke.io",
        "parameters": {
            key.replace("_", "-"): value for key, value in parameters.items()
        },
    }


def stateful_set(
    name: str,
    class_name: str | None,
    size: str,
    replicas: int = 1,
) -> dict[str, Any]:
    """Returns a StatefulSet with one volume claim template named data."""
    pod_spec: dict[str, Any] = {
        "containers": [{"name": name, "image": "example"}]
    }
    claim_spec: dict[str, Any] = {"resources": {"requests": {"storage": size}}}
    if class_name is not None:
        claim_spec["storageClassName"] = class_name
    return {
        "apiVersion": "apps/v1",
        "kind": "StatefulSet",
        "metadata": {"name": name, "namespace": "default"},
        "spec": {
            "replicas": replicas,
            "template": {"spec": pod_spec},
            "volumeClaimTemplates": [
                {"metadata": {"name": "data"}, "spec": claim_spec}
            ],
        },
    }


def plan_dict(
    compute_classes: Iterable[tuple[str, int | str]] = (),
    stateful_sets: Iterable[Mapping[str, Any]] = (),
    **extra: Any,
) -> dict[str, Any]:
    """Returns a single-cluster scaleOutPlan mapping."""
    cluster: dict[str, Any] = {
        "name": "test-cluster",
        "computeClasses": [
            {"name": name, "targetNodes": nodes}
            for name, nodes in compute_classes
        ],
        "statefulSets": [dict(entry) for entry in stateful_sets],
    }
    plan: dict[str, Any] = {
        "name": "test-plan",
        "projectId": "example-project",
        "region": "us-central1",
        "clusters": [cluster],
    }
    plan.update(extra)
    return plan


def region_document(
    *quotas: tuple[str, float, float], project: str | None = None
) -> dict[str, Any]:
    """Returns a regions describe document for us-central1."""
    document: dict[str, Any] = {
        "name": "us-central1",
        "quotas": [
            {"metric": metric, "limit": limit, "usage": usage}
            for metric, limit, usage in quotas
        ],
    }
    if project:
        document["selfLink"] = (
            "https://www.googleapis.com/compute/v1/projects/"
            f"{project}/regions/us-central1"
        )
    return document


def limit_entry(
    value: Any, locations: Sequence[str] = (), **dimensions: str
) -> dict[str, Any]:
    """Returns a Cloud Quotas dimensionsInfos entry."""
    entry: dict[str, Any] = {"details": {"value": value}}
    if locations:
        entry["applicableLocations"] = list(locations)
    if dimensions:
        entry["dimensions"] = dimensions
    return entry


def quota_info(quota_id: str, *entries: Mapping[str, Any]) -> dict[str, Any]:
    """Returns a Cloud Quotas QuotaInfo document."""
    return {"quotaId": quota_id, "dimensionsInfos": list(entries)}


def cloud_quota_infos(
    *zonal_iops: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Returns gcloud quotas info list output with Hyperdisk Balanced quotas.

    The limits follow a project with a raised us-central1 capacity limit and
    the default performance limits. Entries in zonal_iops replace the default
    zonal IOPS entry.
    """
    return [
        quota_info(
            "HDB-TOTAL-GB-per-project-region",
            limit_entry("20480", ["us-central1"], region="us-central1"),
            limit_entry("500", ["us-east1", "us-west1"]),
        ),
        quota_info("HDB-TOTAL-GB-per-project-zone", limit_entry("-1", ZONES)),
        quota_info(
            "HDB-TOTAL-IOPS-per-project-region",
            limit_entry("-1", ["us-central1"]),
        ),
        quota_info(
            "HDB-TOTAL-IOPS-per-project-zone",
            *(zonal_iops or [limit_entry("6000000", ZONES)]),
        ),
        quota_info(
            "HDB-TOTAL-THROUGHPUT-per-project-region",
            limit_entry("-1", ["us-central1"]),
        ),
        quota_info(
            "HDB-TOTAL-THROUGHPUT-per-project-zone",
            limit_entry("2000000", ZONES),
        ),
        # The CLI skips quotas outside Hyperdisk Balanced, even malformed ones.
        {"quotaId": "CPUS-per-project-region", "dimensionsInfos": "skipped"},
    ]


def make_context(
    objects: Iterable[Mapping[str, Any]],
    plan_raw: Mapping[str, Any],
    documents: Iterable[Mapping[str, Any]],
    assumed: int = 81920,
    zonal: Mapping[str, ZonalQuota] | None = None,
) -> PreflightContext:
    """Builds a PreflightContext from objects, a plan, and snapshots.

    The zonal quota, keyed by metric name, applies to every snapshot.
    """
    plan = parse_plan(plan_raw, PlanOverrides())
    inventory = build_inventory(objects)
    lines, assumptions = compute_demand(plan, inventory)
    quotas: dict[tuple[str, str], RegionQuota] = {}
    for document in documents:
        quota = parse_region_document(document, "test")
        quota.zonal.update(zonal or {})
        merge_region_quota(quotas, quota)
    totals = aggregate_by_region(plan, lines)
    return PreflightContext(
        plan=plan,
        inventory=inventory,
        demand_lines=lines,
        quota_checks=build_quota_checks(
            totals, quotas, plan.headroom_percent, assumed
        ),
        zonal_checks=build_zonal_checks(totals, quotas, plan.headroom_percent),
        assumptions=assumptions,
        quota_source="snapshot",
        assumed_hdb_limit_gb=assumed,
        generated_at=TIMESTAMP,
    )


def findings_of(outcome: ValidatorOutcome) -> list[tuple[str, str]]:
    """Returns the rule IDs and severity names of an outcome."""
    return [(f.rule_id, f.severity.name) for f in outcome.result.findings]


def run_one(context: PreflightContext, validator_name: str) -> ValidatorOutcome:
    """Runs one registered validator by name."""
    validator = next(v for v in VALIDATORS if v.name == validator_name)
    return run_validators(context, [validator])[0]


class FakeRunner:
    """Fake gcloud runner keyed by the first two command arguments."""

    def __init__(self, responses: Mapping[str, Any]) -> None:
        self.responses = responses
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> Any:
        self.calls.append(list(args))
        response = self.responses[" ".join(args[:2])]
        if isinstance(response, Exception):
            raise response
        return response
