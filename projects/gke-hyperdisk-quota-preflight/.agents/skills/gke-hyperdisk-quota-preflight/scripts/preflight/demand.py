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

"""Worst-case Hyperdisk Balanced demand of every plan entry."""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable
from typing import Any

from preflight.models import (
    COMPUTE_CLASS_KIND,
    HDB,
    PD_CSI_PROVISIONER,
    Assumption,
    DiskDemand,
    PreflightError,
    Severity,
)
from preflight.plan import (
    ClusterPlan,
    ComputeClassTarget,
    ScaleOutPlan,
    WorkloadTarget,
)
from preflight.sizing import hyperdisk_volume_demand, max_demand
from preflight.specs import (
    Inventory,
    Rung,
    StorageClassSpec,
    VolumeClaimSpec,
)
from preflight.storage import resolve_storage_class


@dataclasses.dataclass(frozen=True)
class DemandLine:
    """Worst-case demand that one plan entry contributes."""

    cluster: str
    project_id: str
    region: str
    kind: str
    name: str
    basis: str
    demand: DiskDemand

    def to_dict(self) -> dict[str, Any]:
        """Returns a JSON-serializable representation of the demand line."""
        return {
            "cluster": self.cluster,
            "projectId": self.project_id,
            "region": self.region,
            "kind": self.kind,
            "name": self.name,
            "basis": self.basis,
            **self.demand.to_dict(),
        }


def storage_pool_assumption(scope: str, disks: str) -> Assumption:
    """Returns the WARN assumption for disks in Hyperdisk Storage Pools.

    Hyperdisk Storage Pools have their own capacity and performance quotas,
    which the CLI does not read, so pool disks count against the Hyperdisk
    Balanced quotas as the worst case.

    Args:
        scope: Location of the disks for the report.
        disks: Description of the disks, such as "100 GB boot disks".

    Returns:
        The assumption.
    """
    return Assumption(
        Severity.WARN,
        scope,
        f"Counted the {disks} in Hyperdisk Storage Pools against the "
        "Hyperdisk Balanced quotas as the worst case. The CLI does not "
        "evaluate Hyperdisk Storage Pool quotas.",
    )


def unspecified_rung_assumption(class_name: str, rung: Rung) -> Assumption:
    """Returns the assumption for a rung without a machine family.

    Args:
        class_name: ComputeClass name.
        rung: Rung whose boot disk type is a worst-case assumption.

    Returns:
        A WARN assumption for existing node pools, whose boot disks can be
        larger than the assumed default, or an INFO assumption otherwise.
    """
    scope = f"ComputeClass {class_name} rung {rung.index}"
    assumed = f"{rung.boot_disk_size_gb} GB {HDB} boot disk"
    if rung.uses_node_pools:
        return Assumption(
            Severity.WARN,
            scope,
            f"The rung selects existing {rung.machine_label}, whose boot "
            f"disks are not in the manifests. Assumed a {assumed}. Compare it "
            "with the boot disks of those node pools.",
        )
    return Assumption(
        Severity.INFO,
        scope,
        "The rung sets no machineFamily or machineType. Assumed a "
        f"{assumed} for worst-case sizing.",
    )


def compute_class_demand(
    cluster: ClusterPlan, target: ComputeClassTarget, inventory: Inventory
) -> tuple[DemandLine, list[Assumption]]:
    """Calculates the worst-case boot disk demand of a ComputeClass target.

    Every node might land on the rung with the largest Hyperdisk Balanced
    boot disk, so the per-node demand is the maximum across all rungs.

    Args:
        cluster: Cluster plan.
        target: ComputeClass scale-out target.
        inventory: Parsed Kubernetes objects.

    Returns:
        A tuple of the demand line and its sizing assumptions.

    Raises:
        PreflightError: If the ComputeClass is invalid or missing from the
            manifests.
    """
    inventory.raise_if_invalid((COMPUTE_CLASS_KIND, "", target.name))
    spec = inventory.compute_classes.get(target.name)
    if spec is None:
        raise PreflightError(
            f"Cluster {cluster.name} references ComputeClass {target.name}, "
            "which is missing from the manifests."
        )
    per_rung = [
        (
            rung,
            # Provisioned boot disk performance replaces the Compute
            # Engine defaults, which apply when the rung omits it.
            hyperdisk_volume_demand(
                rung.boot_disk_type,
                rung.boot_disk_size_gb,
                rung.boot_disk_iops,
                rung.boot_disk_throughput_mibps,
            ),
        )
        for rung in spec.rungs
    ]
    per_node = max_demand(demand for _, demand in per_rung)
    # Rungs with only Persistent Disk boot disks add no Hyperdisk
    # demand, so there is no worst-case rung to name.
    if per_node.capacity_gb:
        # Break capacity ties in favor of the lowest rung index, which
        # GKE tries first.
        worst = max(
            per_rung, key=lambda item: (item[1].capacity_gb, -item[0].index)
        )[0]
        basis = (
            f"{target.target_nodes} nodes x {per_node.capacity_gb} GB "
            f"{worst.boot_disk_type} boot disk (worst case: rung "
            f"{worst.index}, {worst.machine_label})"
        )
    else:
        basis = f"{target.target_nodes} nodes with Persistent Disk boot disks"
    assumptions = [
        unspecified_rung_assumption(spec.name, rung)
        for rung in spec.rungs
        if rung.assumed
    ]
    assumptions.extend(
        storage_pool_assumption(
            f"ComputeClass {spec.name} rung {rung.index}",
            f"{rung.boot_disk_size_gb} GB boot disks",
        )
        for rung in spec.rungs
        if rung.uses_storage_pools
    )
    line = DemandLine(
        cluster=cluster.name,
        project_id=cluster.project_id,
        region=cluster.region,
        kind=COMPUTE_CLASS_KIND,
        name=spec.name,
        basis=basis,
        demand=per_node.scaled(target.target_nodes),
    )
    return line, assumptions


def claim_performance(
    inventory: Inventory,
    claim: VolumeClaimSpec,
    storage_class: StorageClassSpec,
    scope: str,
) -> tuple[int | None, int | None, str, list[Assumption]]:
    """Returns the provisioned performance of the volumes of a claim.

    A VolumeAttributesClass of the PD CSI driver overrides the
    StorageClass performance parameters that it sets.

    Args:
        inventory: Parsed Kubernetes objects.
        claim: Volume claim.
        storage_class: Resolved StorageClass of the claim.
        scope: Claim location for assumption messages.

    Returns:
        A tuple of the provisioned IOPS and throughput, or None for the
        Compute Engine defaults, a sizing basis suffix, and assumptions.
    """
    iops = storage_class.provisioned_iops
    throughput = storage_class.provisioned_throughput_mibps
    name = claim.volume_attributes_class
    if not name:
        return iops, throughput, "", []
    attributes_class = inventory.volume_attributes_classes.get(name)
    if attributes_class is None:
        note = Assumption(
            Severity.WARN,
            scope,
            f"VolumeAttributesClass {name} is missing from the manifests. "
            "Sized the volumes with the StorageClass performance.",
        )
        return iops, throughput, "", [note]
    # Only PD CSI driver parameters change Compute Engine disk
    # performance, so classes for other drivers keep the
    # StorageClass values.
    if attributes_class.driver_name != PD_CSI_PROVISIONER:
        return iops, throughput, "", []
    if attributes_class.provisioned_iops is not None:
        iops = attributes_class.provisioned_iops
    if attributes_class.provisioned_throughput_mibps is not None:
        throughput = attributes_class.provisioned_throughput_mibps
    return iops, throughput, f", VolumeAttributesClass {name}", []


def workload_demand(
    cluster: ClusterPlan, target: WorkloadTarget, inventory: Inventory
) -> tuple[list[DemandLine], list[Assumption]]:
    """Calculates the volume demand of a StatefulSet or PVC target.

    Args:
        cluster: Cluster plan.
        target: Workload scale-out target.
        inventory: Parsed Kubernetes objects.

    Returns:
        A tuple of the demand lines, one per volume claim, and assumptions.

    Raises:
        PreflightError: If the workload is invalid or missing from the
            manifests.
    """
    inventory.raise_if_invalid(target.key)
    workload = inventory.workloads.get(target.key)
    if workload is None:
        raise PreflightError(
            f"Cluster {cluster.name} references {target.kind} "
            f"{target.namespace}/{target.name}, which is missing from the "
            "manifests."
        )
    # The plan targetReplicas overrides the manifest. Every replica
    # counts as net-new demand, which overestimates on purpose.
    replicas = (
        workload.replicas
        if target.target_replicas is None
        else target.target_replicas
    )
    lines, assumptions = [], []
    for claim in workload.claims:
        scope = f"{workload.kind} {workload.namespace}/{workload.name}"
        storage_class, notes = resolve_storage_class(
            inventory, claim.storage_class, f"{scope} claim {claim.name}"
        )
        assumptions.extend(notes)
        # Claims that bind to pre-provisioned volumes create no disks.
        if storage_class is None:
            continue
        iops, throughput, attributes_note, notes = claim_performance(
            inventory, claim, storage_class, f"{scope} claim {claim.name}"
        )
        assumptions.extend(notes)
        if storage_class.uses_storage_pools:
            assumptions.append(
                storage_pool_assumption(
                    f"{scope} claim {claim.name}",
                    f"{claim.size_gb:,} GiB volumes of StorageClass "
                    f"{storage_class.name}",
                )
            )
        per_volume = hyperdisk_volume_demand(
            storage_class.demand_disk_type, claim.size_gb, iops, throughput
        )
        lines.append(
            DemandLine(
                cluster=cluster.name,
                project_id=cluster.project_id,
                region=cluster.region,
                kind=workload.kind,
                name=f"{workload.namespace}/{workload.name}",
                basis=(
                    f"{replicas} x {claim.size_gb:,} GiB {claim.name} volumes "
                    f"(StorageClass {storage_class.name}: "
                    f"{storage_class.describe()}{attributes_note})"
                ),
                demand=per_volume.scaled(replicas),
            )
        )
    return lines, assumptions


def compute_demand(
    plan: ScaleOutPlan, inventory: Inventory
) -> tuple[list[DemandLine], list[Assumption]]:
    """Calculates worst-case demand for every plan entry.

    Args:
        plan: Scale-out plan.
        inventory: Parsed Kubernetes objects.

    Returns:
        A tuple of the demand lines and the sizing assumptions.

    Raises:
        PreflightError: If the plan references a ComputeClass or workload that
            the manifests do not define, or that failed validation.
    """
    lines: list[DemandLine] = []
    assumptions: list[Assumption] = []
    for cluster in plan.clusters:
        for compute_class in cluster.compute_classes:
            line, notes = compute_class_demand(
                cluster, compute_class, inventory
            )
            lines.append(line)
            assumptions.extend(notes)
        for workload in cluster.workloads:
            workload_lines, notes = workload_demand(
                cluster, workload, inventory
            )
            lines.extend(workload_lines)
            assumptions.extend(notes)
    return lines, assumptions


def aggregate_by_region(
    plan: ScaleOutPlan, lines: Iterable[DemandLine]
) -> dict[tuple[str, str], DiskDemand]:
    """Sums demand per project and region, including regions without demand.

    Args:
        plan: Scale-out plan.
        lines: Demand lines.

    Returns:
        Demand keyed by project ID and region.
    """
    totals = {key: DiskDemand() for key in plan.project_regions()}
    for line in lines:
        key = (line.project_id, line.region)
        totals[key] = totals[key] + line.demand
    return totals
