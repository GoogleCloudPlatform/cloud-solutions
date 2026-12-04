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

"""Parsed Kubernetes objects that demand sizing and validators read."""

from __future__ import annotations

import dataclasses

from preflight.models import DYNAMIC, HDB, PreflightError


@dataclasses.dataclass(frozen=True)
class Rung:
    """Effective storage configuration of one ComputeClass priority rung.

    Attributes:
        index: One-based position of the rung in spec.priorities.
        machine_label: Human-readable machine selector of the rung.
        boot_disk_type: Boot disk type that GKE provisions for the rung.
        boot_disk_size_gb: Boot disk size in GB.
        assumed: Whether the boot disk type is a worst-case assumption.
        boot_disk_iops: storage.bootDiskProvisionedIops, or None for the
            Compute Engine default.
        boot_disk_throughput_mibps: storage.bootDiskProvisionedThroughput,
            or None for the Compute Engine default.
        uses_storage_pools: Whether the rung sets
            storage.bootDiskStoragePools.
        uses_node_pools: Whether the rung selects existing node pools, whose
            boot disks the manifests do not describe.
    """

    index: int
    machine_label: str
    boot_disk_type: str
    boot_disk_size_gb: int
    assumed: bool
    boot_disk_iops: int | None = None
    boot_disk_throughput_mibps: int | None = None
    uses_storage_pools: bool = False
    uses_node_pools: bool = False


@dataclasses.dataclass(frozen=True)
class ComputeClassSpec:
    """Parsed GKE ComputeClass priority ladder."""

    name: str
    rungs: tuple[Rung, ...]


@dataclasses.dataclass(frozen=True)
class StorageClassSpec:
    """Parsed Kubernetes StorageClass parameters relevant to block storage.

    Attributes:
        name: StorageClass name.
        disk_type: Value of the type parameter, or an empty string for
            provisioners that do not create Compute Engine disks.
        pd_type: Persistent Disk type of a dynamic StorageClass.
        hyperdisk_type: Hyperdisk type of a dynamic StorageClass.
        provisioned_iops: provisioned-iops-on-create, if set.
        provisioned_throughput_mibps: provisioned-throughput-on-create.
        is_default: Whether the StorageClass is the cluster default.
        uses_storage_pools: Whether the storage-pools parameter places the
            volumes in Hyperdisk Storage Pools.
    """

    name: str
    disk_type: str
    pd_type: str = ""
    hyperdisk_type: str = ""
    provisioned_iops: int | None = None
    provisioned_throughput_mibps: int | None = None
    is_default: bool = False
    uses_storage_pools: bool = False

    @property
    def demand_disk_type(self) -> str:
        """Returns the disk type that worst-case sizing applies to."""
        # A dynamic StorageClass can provision Hyperdisk, so size it as
        # its Hyperdisk type, or as Hyperdisk Balanced when unset, to
        # cover the worst case for Hyperdisk quota.
        if self.disk_type == DYNAMIC:
            return self.hyperdisk_type or HDB
        return self.disk_type

    def describe(self) -> str:
        """Returns a short description of the provisioned disk type."""
        if self.disk_type == DYNAMIC:
            pd_type = self.pd_type or "default Persistent Disk"
            return f"dynamic {pd_type} or {self.demand_disk_type}"
        return self.disk_type or "non-block storage"


@dataclasses.dataclass(frozen=True)
class VolumeClaimSpec:
    """Parsed PersistentVolumeClaim or volume claim template.

    Attributes:
        name: Claim or template name.
        storage_class: storageClassName, None for the cluster default, or an
            empty string for claims that bind to pre-provisioned volumes.
        size_gb: Requested size rounded up to whole GiB.
        volume_attributes_class: volumeAttributesClassName, or an empty
            string when the claim sets none.
    """

    name: str
    storage_class: str | None
    size_gb: int
    volume_attributes_class: str = ""


@dataclasses.dataclass(frozen=True)
class VolumeAttributesClassSpec:
    """Parsed storage.k8s.io VolumeAttributesClass.

    Attributes:
        name: VolumeAttributesClass name.
        driver_name: CSI driver that applies the parameters.
        provisioned_iops: iops parameter, or None when unset.
        provisioned_throughput_mibps: throughput parameter, or None when
            unset.
    """

    name: str
    driver_name: str
    provisioned_iops: int | None = None
    provisioned_throughput_mibps: int | None = None


@dataclasses.dataclass(frozen=True)
class WorkloadSpec:
    """Parsed StatefulSet or standalone PersistentVolumeClaim.

    Attributes:
        kind: StatefulSet or PersistentVolumeClaim.
        name: Object name.
        namespace: Object namespace.
        replicas: Replica count from the manifest.
        claims: Volume claims that each replica creates.
    """

    kind: str
    name: str
    namespace: str
    replicas: int
    claims: tuple[VolumeClaimSpec, ...]

    @property
    def key(self) -> tuple[str, str, str]:
        """Returns the inventory key of the workload."""
        return (self.kind, self.namespace, self.name)


@dataclasses.dataclass
class Inventory:
    """Kubernetes objects that the plan references.

    Demand sizing reads the inventory, and validators can read it through
    PreflightContext.inventory.
    """

    compute_classes: dict[str, ComputeClassSpec] = dataclasses.field(
        default_factory=dict
    )
    storage_classes: dict[str, StorageClassSpec] = dataclasses.field(
        default_factory=dict
    )
    volume_attributes_classes: dict[str, VolumeAttributesClassSpec] = (
        dataclasses.field(default_factory=dict)
    )
    # Key workloads by kind, namespace, and name because a
    # StatefulSet and a standalone PersistentVolumeClaim, or objects
    # in different namespaces, can share a name.
    workloads: dict[tuple[str, str, str], WorkloadSpec] = dataclasses.field(
        default_factory=dict
    )
    # Validation errors of ComputeClasses and workloads, keyed like workloads
    # with an empty namespace for ComputeClasses. The error applies only when
    # a plan entry references the object.
    invalid: dict[tuple[str, str, str], str] = dataclasses.field(
        default_factory=dict
    )

    def raise_if_invalid(self, key: tuple[str, str, str]) -> None:
        """Raises the deferred validation error of a referenced object.

        Args:
            key: Kind, namespace, and name of the object. ComputeClasses use
                an empty namespace.

        Raises:
            PreflightError: If the manifests define the object, but it failed
                validation.
        """
        message = self.invalid.get(key)
        if message is not None:
            raise PreflightError(message)
