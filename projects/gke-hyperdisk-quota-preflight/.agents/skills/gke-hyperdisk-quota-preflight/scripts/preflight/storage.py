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

"""Parsing of storage objects and the inventory of the manifests.

The module parses StorageClasses, VolumeAttributesClasses, volume claims,
and StatefulSets, and builds the inventory of the supported Kubernetes
objects.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from preflight.compute_classes import parse_compute_class
from preflight.models import (
    COMPUTE_CLASS_KIND,
    DYNAMIC,
    HDB,
    PD_BALANCED,
    PD_CSI_PROVISIONER,
    PD_SSD,
    PD_STANDARD,
    PERSISTENT_VOLUME_CLAIM_KIND,
    STATEFUL_SET_KIND,
    STORAGE_CLASS_KIND,
    VOLUME_ATTRIBUTES_CLASS_KIND,
    Assumption,
    PreflightError,
    Severity,
)
from preflight.specs import (
    Inventory,
    StorageClassSpec,
    VolumeAttributesClassSpec,
    VolumeClaimSpec,
    WorkloadSpec,
)
from preflight.values import (
    as_int,
    as_list,
    as_mapping,
    kubernetes_name,
    object_name,
    object_namespace,
    parse_iops,
    parse_throughput_mibps,
    quantity_to_gib,
    report_text,
)

LOGGER = logging.getLogger(__name__)

COMPUTE_CLASS_API_GROUP = "cloud.google.com/"

# In-tree and CSI provisioners that create Compute Engine disks.
# StorageClasses of other provisioners add no disk demand.
BLOCK_STORAGE_PROVISIONERS = frozenset(
    {"kubernetes.io/gce-pd", PD_CSI_PROVISIONER}
)
# Check the deprecated beta annotation too so older manifests
# still mark a default StorageClass.
DEFAULT_CLASS_ANNOTATIONS = (
    "storageclass.kubernetes.io/is-default-class",
    "storageclass.beta.kubernetes.io/is-default-class",
)
GKE_DEFAULT_STORAGE_CLASS = "standard-rwo"
# Parameters that the CLI assumes for built-in GKE StorageClasses
# that claims reference but the manifests do not define.
BUILTIN_STORAGE_CLASS_PARAMETERS = {
    "dynamic-rwo": {
        "type": DYNAMIC,
        "pd-type": PD_BALANCED,
        "hyperdisk-type": HDB,
        "use-allowed-disk-topology": "true",
    },
    "premium-rwo": {"type": PD_SSD},
    "standard": {"type": PD_STANDARD},
    "standard-rwo": {"type": PD_BALANCED},
}


def storage_class_from_parameters(
    name: str,
    provisioner: str,
    parameters: Mapping[str, str],
    is_default: bool = False,
) -> StorageClassSpec:
    """Builds a StorageClassSpec from provisioner and parameters.

    Args:
        name: StorageClass name.
        provisioner: StorageClass provisioner.
        parameters: StorageClass parameters with string values.
        is_default: Whether the StorageClass is the cluster default.

    Returns:
        The parsed StorageClass.

    Raises:
        PreflightError: If a performance parameter is invalid.
    """
    context = f"StorageClass {name}"
    # Treat a missing provisioner as block storage so sizing stays
    # worst case, and fall back to pd-standard, the default type of
    # the Compute Engine disk provisioners.
    if provisioner and provisioner not in BLOCK_STORAGE_PROVISIONERS:
        # Other provisioners own their parameters, so an unrelated
        # StorageClass cannot fail the run, and its volumes add no demand.
        return StorageClassSpec(name=name, disk_type="", is_default=is_default)
    disk_type = report_text(parameters.get("type", PD_STANDARD)).lower()
    return StorageClassSpec(
        name=name,
        disk_type=disk_type,
        pd_type=report_text(parameters.get("pd-type", "")).lower(),
        hyperdisk_type=report_text(
            parameters.get("hyperdisk-type", "")
        ).lower(),
        provisioned_iops=parse_iops(
            parameters.get("provisioned-iops-on-create"),
            f"{context} provisioned-iops-on-create",
        ),
        provisioned_throughput_mibps=parse_throughput_mibps(
            parameters.get("provisioned-throughput-on-create"),
            f"{context} provisioned-throughput-on-create",
        ),
        is_default=is_default,
    )


def parse_storage_class(obj: Mapping[str, Any]) -> StorageClassSpec:
    """Parses a storage.k8s.io/v1 StorageClass.

    Args:
        obj: StorageClass object.

    Returns:
        The parsed StorageClass.

    Raises:
        PreflightError: If the object has an invalid structure.
    """
    name = object_name(obj)
    raw_parameters = as_mapping(
        obj.get("parameters"), f"StorageClass {name} parameters"
    )
    # YAML can parse unquoted values such as true or 3000 as
    # non-strings, so normalize every parameter to text.
    parameters = {
        str(key): str(value).strip() for key, value in raw_parameters.items()
    }
    metadata = as_mapping(obj.get("metadata"), f"StorageClass {name} metadata")
    annotations = as_mapping(
        metadata.get("annotations"), f"StorageClass {name} annotations"
    )
    is_default = any(
        str(annotations.get(key, "")).lower() == "true"
        for key in DEFAULT_CLASS_ANNOTATIONS
    )
    return storage_class_from_parameters(
        name, str(obj.get("provisioner") or ""), parameters, is_default
    )


def parse_volume_claim(obj: Mapping[str, Any], context: str) -> VolumeClaimSpec:
    """Parses a PersistentVolumeClaim or a volume claim template.

    Args:
        obj: PersistentVolumeClaim object or volumeClaimTemplates entry.
        context: Location of the claim for error messages.

    Returns:
        The parsed claim.

    Raises:
        PreflightError: If the claim has no storage request, or its name or
            storageClassName is invalid.
    """
    metadata = as_mapping(obj.get("metadata"), f"{context} metadata")
    spec = as_mapping(obj.get("spec"), f"{context} spec")
    resources = as_mapping(spec.get("resources"), f"{context} resources")
    requests = as_mapping(resources.get("requests"), f"{context} requests")
    if "storage" not in requests:
        raise PreflightError(
            f"{context} must set spec.resources.requests.storage."
        )
    # Keep None, which selects the cluster default StorageClass,
    # distinct from an empty string, which disables dynamic
    # provisioning and binds to a pre-provisioned volume.
    storage_class = spec.get("storageClassName")
    attributes_class = spec.get("volumeAttributesClassName")
    return VolumeClaimSpec(
        name=kubernetes_name(metadata.get("name"), f"{context} name")
        or "unnamed",
        storage_class=(
            None
            if storage_class is None
            else kubernetes_name(storage_class, f"{context} storageClassName")
        ),
        size_gb=quantity_to_gib(requests["storage"], f"{context} storage"),
        volume_attributes_class=(
            kubernetes_name(
                attributes_class, f"{context} volumeAttributesClassName"
            )
            if attributes_class
            else ""
        ),
    )


def parse_volume_attributes_class(
    obj: Mapping[str, Any],
) -> VolumeAttributesClassSpec:
    """Parses a storage.k8s.io VolumeAttributesClass.

    Args:
        obj: VolumeAttributesClass object.

    Returns:
        The parsed VolumeAttributesClass.

    Raises:
        PreflightError: If the name or a performance parameter is
            invalid.
    """
    name = object_name(obj)
    context = f"VolumeAttributesClass {name}"
    driver_name = report_text(obj.get("driverName") or "")
    # Only PD CSI driver parameters size Compute Engine disks, so parameters
    # of other drivers, such as throughput in MiB/s units, stay unparsed.
    if driver_name != PD_CSI_PROVISIONER:
        return VolumeAttributesClassSpec(name=name, driver_name=driver_name)
    parameters = as_mapping(obj.get("parameters"), f"{context} parameters")
    return VolumeAttributesClassSpec(
        name=name,
        driver_name=driver_name,
        provisioned_iops=parse_iops(parameters.get("iops"), f"{context} iops"),
        provisioned_throughput_mibps=parse_throughput_mibps(
            parameters.get("throughput"), f"{context} throughput"
        ),
    )


def parse_stateful_set(obj: Mapping[str, Any]) -> WorkloadSpec:
    """Parses an apps/v1 StatefulSet.

    Args:
        obj: StatefulSet object.

    Returns:
        The parsed workload.

    Raises:
        PreflightError: If the object, its replica count, or a volume claim
            template is invalid.
    """
    name, namespace = object_name(obj), object_namespace(obj)
    context = f"StatefulSet {namespace}/{name}"
    spec = as_mapping(obj.get("spec"), f"{context} spec")
    templates = as_list(
        spec.get("volumeClaimTemplates"), f"{context} volumeClaimTemplates"
    )
    claims = tuple(
        parse_volume_claim(
            as_mapping(item, f"{context} volume claim template"),
            f"{context} volume claim template",
        )
        for item in templates
    )
    return WorkloadSpec(
        kind=STATEFUL_SET_KIND,
        name=name,
        namespace=namespace,
        # Kubernetes defaults spec.replicas to 1 when the manifest omits
        # it, and an explicit null means the same.
        replicas=(
            1
            if spec.get("replicas") is None
            else as_int(spec["replicas"], f"{context} replicas")
        ),
        claims=claims,
    )


def parse_persistent_volume_claim(obj: Mapping[str, Any]) -> WorkloadSpec:
    """Parses a standalone v1 PersistentVolumeClaim.

    Args:
        obj: PersistentVolumeClaim object.

    Returns:
        The parsed workload with one claim.

    Raises:
        PreflightError: If the object or its storage request is invalid.
    """
    name, namespace = object_name(obj), object_namespace(obj)
    claim = parse_volume_claim(obj, f"PersistentVolumeClaim {namespace}/{name}")
    return WorkloadSpec(
        kind=PERSISTENT_VOLUME_CLAIM_KIND,
        name=name,
        namespace=namespace,
        replicas=1,
        claims=(claim,),
    )


def builtin_storage_class(name: str) -> StorageClassSpec:
    """Returns the assumed parameters of a built-in GKE StorageClass.

    Args:
        name: Built-in StorageClass name.

    Returns:
        The StorageClass.
    """
    return storage_class_from_parameters(
        name,
        PD_CSI_PROVISIONER,
        BUILTIN_STORAGE_CLASS_PARAMETERS[name],
        is_default=name == GKE_DEFAULT_STORAGE_CLASS,
    )


def resolve_storage_class(
    inventory: Inventory, name: str | None, scope: str
) -> tuple[StorageClassSpec | None, list[Assumption]]:
    """Resolves a storageClassName to a StorageClass.

    Args:
        inventory: Parsed Kubernetes objects.
        name: storageClassName, None for the cluster default, or an empty
            string for claims that bind to pre-provisioned volumes.
        scope: Claim location for assumption messages.

    Returns:
        A tuple of the StorageClass, or None for pre-provisioned volumes, and
        the assumptions that the resolution made.
    """
    # An empty storageClassName binds to an existing volume, so the
    # claim creates no new disk.
    if name == "":
        return None, []
    assumptions = []
    if name is None:
        # Sort by name so the choice is deterministic when the manifests
        # mark more than one default StorageClass.
        defaults = sorted(
            (sc for sc in inventory.storage_classes.values() if sc.is_default),
            key=lambda sc: sc.name,
        )
        if defaults:
            return defaults[0], []
        name = GKE_DEFAULT_STORAGE_CLASS
        assumptions.append(
            Assumption(
                Severity.INFO,
                scope,
                "No default StorageClass in the manifests. Assumed the GKE "
                f"default {GKE_DEFAULT_STORAGE_CLASS} ({PD_BALANCED}).",
            )
        )
    if name in inventory.storage_classes:
        return inventory.storage_classes[name], assumptions
    if name in BUILTIN_STORAGE_CLASS_PARAMETERS:
        storage_class = builtin_storage_class(name)
        assumptions.append(
            Assumption(
                Severity.INFO,
                scope,
                f"Assumed the built-in GKE StorageClass {name} "
                f"({storage_class.describe()}).",
            )
        )
        return storage_class, assumptions
    # Assume Hyperdisk Balanced for an unknown StorageClass so
    # sizing errs toward higher quota demand.
    assumptions.append(
        Assumption(
            Severity.WARN,
            scope,
            f"StorageClass {name} is missing from the manifests. Assumed "
            f"{HDB} volumes for worst-case sizing.",
        )
    )
    return StorageClassSpec(name=name, disk_type=HDB), assumptions


def add_plan_target(
    inventory: Inventory, obj: Mapping[str, Any], kind: str
) -> None:
    """Adds a ComputeClass, StatefulSet, or PersistentVolumeClaim.

    Plan entries reference these objects by identity, and an export with
    --all-namespaces includes unrelated objects. The function defers the
    validation error of an invalid object until a plan entry references it,
    so that an unrelated object cannot fail the run.

    Args:
        inventory: Inventory to update.
        obj: ComputeClass, StatefulSet, or PersistentVolumeClaim object.
        kind: Kind of the object.

    Raises:
        PreflightError: If the name or namespace of the object is invalid.
            The Kubernetes API server validates both, so an invalid identity
            means a hand-edited manifest that no plan entry can reference.
    """
    namespace = "" if kind == COMPUTE_CLASS_KIND else object_namespace(obj)
    key = (kind, namespace, object_name(obj))
    try:
        if kind == COMPUTE_CLASS_KIND:
            spec = parse_compute_class(obj)
            inventory.compute_classes[spec.name] = spec
        else:
            workload = (
                parse_stateful_set(obj)
                if kind == STATEFUL_SET_KIND
                else parse_persistent_volume_claim(obj)
            )
            inventory.workloads[workload.key] = workload
    except PreflightError as error:
        # The later, invalid definition replaces an earlier, valid one, so
        # neither demand sizing nor validators see the stale object.
        if kind == COMPUTE_CLASS_KIND:
            inventory.compute_classes.pop(key[2], None)
        else:
            inventory.workloads.pop(key, None)
        inventory.invalid[key] = str(error)
        LOGGER.warning(
            "Skipping an invalid %s until a plan entry references it: %s",
            kind,
            error,
        )
    else:
        inventory.invalid.pop(key, None)


def add_to_inventory(inventory: Inventory, obj: Mapping[str, Any]) -> None:
    """Adds one supported Kubernetes object to the inventory.

    Later definitions replace earlier definitions with the same identity.

    Args:
        inventory: Inventory to update.
        obj: Kubernetes object.

    Raises:
        PreflightError: If a StorageClass or VolumeAttributesClass is invalid,
            or another supported object has an invalid name or namespace.
    """
    kind = str(obj.get("kind"))
    api_version = str(obj.get("apiVersion") or "")
    # Match the API group so ComputeClass kinds from other API
    # groups do not enter the inventory.
    if (
        kind == COMPUTE_CLASS_KIND
        and api_version.startswith(COMPUTE_CLASS_API_GROUP)
    ) or kind in (STATEFUL_SET_KIND, PERSISTENT_VOLUME_CLAIM_KIND):
        add_plan_target(inventory, obj, kind)
    elif kind == STORAGE_CLASS_KIND:
        storage_class = parse_storage_class(obj)
        inventory.storage_classes[storage_class.name] = storage_class
    elif kind == VOLUME_ATTRIBUTES_CLASS_KIND:
        attributes_class = parse_volume_attributes_class(obj)
        inventory.volume_attributes_classes[attributes_class.name] = (
            attributes_class
        )
    else:
        LOGGER.debug("Ignoring unsupported %s object", kind)


def build_inventory(objects: Iterable[Mapping[str, Any]]) -> Inventory:
    """Builds an inventory of supported Kubernetes objects.

    Args:
        objects: Kubernetes objects.

    Returns:
        The inventory.

    Raises:
        PreflightError: If a StorageClass or VolumeAttributesClass is invalid,
            or another supported object has an invalid name or namespace.
    """
    inventory = Inventory()
    for obj in objects:
        add_to_inventory(inventory, obj)
    return inventory
