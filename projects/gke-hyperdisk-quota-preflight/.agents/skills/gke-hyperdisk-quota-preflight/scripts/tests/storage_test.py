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

"""Tests of StorageClass and claim parsing."""

import unittest
from typing import Any

from preflight.demand import compute_demand
from preflight.models import (
    COMPUTE_CLASS_KIND,
    HDB,
    STATEFUL_SET_KIND,
    Assumption,
    PreflightError,
    Severity,
)
from preflight.plan import PlanOverrides, parse_plan
from preflight.specs import Inventory, StorageClassSpec
from preflight.storage import (
    build_inventory,
    parse_storage_class,
    resolve_storage_class,
)

from .helpers import compute_class, plan_dict, rung, stateful_set, storage_class


class StorageClassParsingTest(unittest.TestCase):
    """Tests of StorageClass parsing and resolution."""

    def test_hyperdisk_parameters(self) -> None:
        parsed = parse_storage_class(
            storage_class(
                "hd",
                type="hyperdisk-balanced",
                provisioned_iops_on_create="3600",
                provisioned_throughput_on_create="200Mi",
            )
        )
        self.assertEqual(parsed.demand_disk_type, HDB)
        self.assertEqual(parsed.provisioned_iops, 3600)
        self.assertEqual(parsed.provisioned_throughput_mibps, 200)

    def test_dynamic_storage_class(self) -> None:
        parsed = parse_storage_class(
            storage_class(
                "dyn",
                type="dynamic",
                pd_type="pd-balanced",
                hyperdisk_type="hyperdisk-balanced",
                use_allowed_disk_topology="true",
            )
        )
        self.assertEqual(parsed.demand_disk_type, HDB)
        self.assertEqual(
            parsed.describe(), "dynamic pd-balanced or hyperdisk-balanced"
        )

    def test_defaults_and_non_block_provisioners(self) -> None:
        standard = parse_storage_class(storage_class("std", default=True))
        self.assertEqual(standard.disk_type, "pd-standard")
        self.assertTrue(standard.is_default)
        filestore = storage_class("files", tier="standard")
        filestore["provisioner"] = "filestore.csi.storage.gke.io"
        parsed = parse_storage_class(filestore)
        self.assertEqual(parsed.disk_type, "")
        self.assertEqual(parsed.describe(), "non-block storage")

    def resolve(
        self, inventory: Inventory, name: str | None
    ) -> tuple[StorageClassSpec, list[Assumption]]:
        """Resolves a StorageClass name, failing when it resolves to none."""
        storage_class_spec, notes = resolve_storage_class(
            inventory, name, "scope"
        )
        if storage_class_spec is None:
            self.fail(f"{name!r} resolved to no StorageClass")
        return storage_class_spec, notes

    def test_storage_class_resolution(self) -> None:
        inventory = build_inventory(
            [storage_class("cluster-default", default=True, type="pd-ssd")]
        )
        default, notes = self.resolve(inventory, None)
        self.assertEqual((default.name, notes), ("cluster-default", []))
        self.assertEqual(
            resolve_storage_class(inventory, "", "scope"), (None, [])
        )
        builtin, notes = self.resolve(inventory, "premium-rwo")
        self.assertEqual(builtin.disk_type, "pd-ssd")
        self.assertEqual(notes[0].severity, Severity.INFO)
        unknown, notes = self.resolve(inventory, "typo-class")
        self.assertEqual(unknown.demand_disk_type, HDB)
        self.assertEqual(notes[0].severity, Severity.WARN)
        empty = build_inventory([])
        # Without an exported default, the claim sizes Hyperdisk Balanced
        # as the worst case, because a cluster can mark a Hyperdisk default.
        gke_default, notes = self.resolve(empty, None)
        self.assertEqual(
            (gke_default.name, gke_default.demand_disk_type), ("default", HDB)
        )
        self.assertEqual(
            notes,
            [
                Assumption(
                    Severity.WARN,
                    "scope",
                    f"No default StorageClass in the manifests. Assumed {HDB} "
                    "volumes for worst-case sizing. Export the StorageClasses "
                    "of the cluster to size its actual default.",
                )
            ],
        )
        # GKE does not document dynamic-rwo as a built-in StorageClass, so it
        # takes the unknown StorageClass path.
        dynamic, notes = self.resolve(empty, "dynamic-rwo")
        self.assertEqual(dynamic.demand_disk_type, HDB)
        self.assertEqual(notes[0].severity, Severity.WARN)

    def test_storage_pools_parameter(self) -> None:
        pooled = storage_class("pooled", type=HDB, storage_pools="pool-a")
        inventory = build_inventory([pooled, storage_class("plain", type=HDB)])
        self.assertTrue(inventory.storage_classes["pooled"].uses_storage_pools)
        self.assertFalse(inventory.storage_classes["plain"].uses_storage_pools)


class OtherDriverParametersTest(unittest.TestCase):
    """Tests that parameters of other storage drivers cannot fail the run."""

    def test_other_drivers_are_not_parsed(self) -> None:
        filestore = storage_class(
            "files", provisioned_throughput_on_create="250MiB/s"
        )
        filestore["provisioner"] = "filestore.csi.storage.gke.io"
        ebs = {
            "apiVersion": "storage.k8s.io/v1",
            "kind": "VolumeAttributesClass",
            "metadata": {"name": "ebs"},
            "driverName": "ebs.csi.aws.com",
            "parameters": {"throughput": "125MiB/s", "iops": "3000x"},
        }
        inventory = build_inventory([filestore, ebs])
        self.assertEqual(
            inventory.storage_classes["files"],
            StorageClassSpec(name="files", disk_type=""),
        )
        attributes_class = inventory.volume_attributes_classes["ebs"]
        self.assertEqual(
            (
                attributes_class.driver_name,
                attributes_class.provisioned_iops,
                attributes_class.provisioned_throughput_mibps,
            ),
            ("ebs.csi.aws.com", None, None),
        )
        # The same values still fail a PD CSI class.
        pd = dict(ebs, driverName="pd.csi.storage.gke.io")
        with self.assertRaises(PreflightError):
            build_inventory([pd])


class DeferredValidationTest(unittest.TestCase):
    """Tests of objects that only fail the run when the plan references them."""

    BAD_SIZE = (
        "StatefulSet default/other volume claim template storage has an "
        "unsupported Kubernetes quantity: '-1Gi'."
    )
    NO_PRIORITIES = "ComputeClass autopilot has no spec.priorities entries."

    def unrelated(self) -> list[dict[str, Any]]:
        """Returns valid targets and invalid objects that no plan targets."""
        return [
            compute_class("cc", rung("n4", HDB, 100)),
            compute_class("autopilot"),
            stateful_set("db", "hdb", "10Gi"),
            stateful_set("other", "hdb", "-1Gi"),
            storage_class("hdb", type=HDB),
        ]

    def demand(self, objects: list[dict[str, Any]], **plan: Any) -> int:
        """Returns the total capacity demand of a plan."""
        lines, _ = compute_demand(
            parse_plan(plan_dict(**plan), PlanOverrides()),
            build_inventory(objects),
        )
        return sum(line.demand.capacity_gb for line in lines)

    def test_unreferenced_invalid_objects_are_skipped(self) -> None:
        with self.assertLogs("preflight.storage", "WARNING") as logs:
            inventory = build_inventory(self.unrelated())
        self.assertEqual(
            inventory.invalid,
            {
                (COMPUTE_CLASS_KIND, "", "autopilot"): self.NO_PRIORITIES,
                (STATEFUL_SET_KIND, "default", "other"): self.BAD_SIZE,
            },
        )
        self.assertEqual(len(logs.output), 2)
        # 1 node x 100 GB + 1 replica x 10 GiB.
        with self.assertLogs("preflight.storage", "WARNING"):
            demand = self.demand(
                self.unrelated(),
                compute_classes=[("cc", 1)],
                stateful_sets=[{"name": "db"}],
            )
        self.assertEqual(demand, 110)

    def test_referenced_invalid_objects_fail(self) -> None:
        for plan, message in (
            ({"compute_classes": [("autopilot", 1)]}, self.NO_PRIORITIES),
            ({"stateful_sets": [{"name": "other"}]}, self.BAD_SIZE),
        ):
            with (
                self.subTest(message=message),
                self.assertLogs("preflight.storage", "WARNING"),
                self.assertRaises(PreflightError) as caught,
            ):
                self.demand(self.unrelated(), **plan)
            self.assertEqual(str(caught.exception), message)

    def test_later_definitions_replace_earlier_ones(self) -> None:
        valid = stateful_set("db", "hdb", "10Gi")
        invalid = stateful_set("db", "hdb", "-1Gi")
        plan = {"stateful_sets": [{"name": "db"}]}
        self.assertEqual(self.demand([invalid, valid], **plan), 10)
        with self.assertLogs("preflight.storage", "WARNING"):
            shadowed = build_inventory(
                [compute_class("db", rung("n4")), valid, invalid]
            )
        # The ComputeClass with the same name stays.
        self.assertEqual(
            (list(shadowed.compute_classes), shadowed.workloads),
            (["db"], {}),
        )
        with (
            self.assertLogs("preflight.storage", "WARNING"),
            self.assertRaises(PreflightError),
        ):
            self.demand([valid, invalid], **plan)

    def test_explicit_nulls_use_the_defaults(self) -> None:
        workload = stateful_set("db", "hdb", "10Gi", replicas=3)
        workload["spec"]["replicas"] = None
        boot = rung("n4", HDB, 100)
        boot["storage"]["bootDiskSize"] = None
        # 1 replica x 10 GiB + 1 node x the 100 GB default boot disk.
        self.assertEqual(
            self.demand(
                [compute_class("cc", boot), workload],
                compute_classes=[("cc", 1)],
                stateful_sets=[{"name": "db"}],
            ),
            110,
        )


if __name__ == "__main__":
    unittest.main()
