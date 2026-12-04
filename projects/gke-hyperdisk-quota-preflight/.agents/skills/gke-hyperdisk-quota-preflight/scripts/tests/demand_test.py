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

"""Tests for the worst-case demand of ComputeClass and workload targets."""

import unittest
from collections.abc import Iterable, Mapping
from typing import Any

from preflight.demand import (
    DemandLine,
    aggregate_by_region,
    claim_performance,
    compute_class_demand,
    compute_demand,
    workload_demand,
)
from preflight.models import (
    HDB,
    Assumption,
    DiskDemand,
    PreflightError,
    Severity,
)
from preflight.plan import PlanOverrides, ScaleOutPlan, parse_plan
from preflight.specs import Inventory
from preflight.storage import build_inventory

from .helpers import (
    compute_class,
    plan_dict,
    rung,
    stateful_set,
    storage_class,
)

FAST_CLASS = storage_class(
    "fast",
    type=HDB,
    provisioned_iops_on_create="6000",
    provisioned_throughput_on_create="250Mi",
)


def parse(raw: Mapping[str, Any]) -> ScaleOutPlan:
    """Parses a scale-out plan mapping without overrides."""
    return parse_plan(raw, PlanOverrides())


def attributes_class(
    name: str, driver: str, **parameters: str
) -> dict[str, Any]:
    """Returns a VolumeAttributesClass with the given driver and parameters."""
    return {
        "apiVersion": "storage.k8s.io/v1",
        "kind": "VolumeAttributesClass",
        "metadata": {"name": name},
        "driverName": driver,
        "parameters": parameters,
    }


def database(attributes_class_name: str | None = None) -> dict[str, Any]:
    """Returns a two-replica StatefulSet with 100 GiB volumes of fast."""
    workload = stateful_set("db", "fast", "100Gi", replicas=2)
    if attributes_class_name:
        claim = workload["spec"]["volumeClaimTemplates"][0]["spec"]
        claim["volumeAttributesClassName"] = attributes_class_name
    return workload


class ComputeClassDemandTest(unittest.TestCase):
    """Tests the worst-case boot disk demand of ComputeClass targets."""

    def demand(
        self, priorities: Iterable[Mapping[str, Any]], nodes: int
    ) -> tuple[DemandLine, list[Assumption]]:
        """Returns the demand line and assumptions of a ComputeClass cc."""
        inventory = build_inventory([compute_class("cc", *priorities)])
        cluster = parse(plan_dict([("cc", nodes)])).clusters[0]
        return compute_class_demand(
            cluster, cluster.compute_classes[0], inventory
        )

    def test_largest_hyperdisk_rung_sets_per_node_demand(self) -> None:
        line, assumptions = self.demand(
            [
                rung("n4", HDB, 100),
                rung("c4", HDB, 200),
                rung("n2", "pd-balanced", 500),
            ],
            3,
        )
        # 200 GB: 4,200 IOPS and 440 MiB/s, of which 3,000 IOPS and
        # 140 MiB/s are free baseline per node.
        self.assertEqual(
            line.demand,
            DiskDemand(
                capacity_gb=600,
                iops=3600,
                throughput_mibps=900,
                provisioned_gib=600,
                provisioned_iops=12600,
                provisioned_throughput_mibps=1320,
            ),
        )
        self.assertEqual(
            line.basis,
            "3 nodes x 200 GB hyperdisk-balanced boot disk "
            "(worst case: rung 2, c4)",
        )
        self.assertEqual(
            (line.cluster, line.project_id, line.region, line.kind, line.name),
            (
                "test-cluster",
                "example-project",
                "us-central1",
                "ComputeClass",
                "cc",
            ),
        )
        self.assertEqual(assumptions, [])

    def test_equal_rungs_report_the_first_rung(self) -> None:
        line, _ = self.demand([rung("n4", HDB, 200), rung("c4", HDB, 200)], 1)
        self.assertTrue(line.basis.endswith("(worst case: rung 1, n4)"))

    def test_persistent_disk_rungs_add_no_demand(self) -> None:
        line, assumptions = self.demand([rung("n2", "pd-balanced", 500)], 4)
        self.assertEqual(line.demand, DiskDemand())
        self.assertEqual(line.basis, "4 nodes with Persistent Disk boot disks")
        self.assertEqual(assumptions, [])

    def test_unspecified_rung_discloses_assumption(self) -> None:
        line, assumptions = self.demand([{"gpu": {"type": "nvidia-l4"}}], 2)
        self.assertEqual(line.demand.capacity_gb, 200)
        self.assertEqual(
            assumptions,
            [
                Assumption(
                    Severity.INFO,
                    "ComputeClass cc rung 1",
                    "The rung sets no machineFamily or machineType. Assumed "
                    f"a 100 GB {HDB} boot disk for worst-case sizing.",
                )
            ],
        )

    def test_node_pool_rung_warns_about_unknown_boot_disks(self) -> None:
        line, assumptions = self.demand(
            [{"nodepools": ["pool-a", "pool-b"]}], 2
        )
        # The rung still counts the default 100 GB boot disk per node.
        self.assertEqual(line.demand.capacity_gb, 200)
        self.assertEqual(
            assumptions,
            [
                Assumption(
                    Severity.WARN,
                    "ComputeClass cc rung 1",
                    "The rung selects existing node pools pool-a, pool-b, "
                    "whose boot disks are not in the manifests. Assumed a "
                    f"100 GB {HDB} boot disk. Compare it with the boot disks "
                    "of those node pools.",
                )
            ],
        )

    def test_provisioned_boot_disk_performance_replaces_defaults(
        self,
    ) -> None:
        tuned = rung("n4", HDB, 200)
        tuned["storage"]["bootDiskProvisionedIops"] = 10000
        tuned["storage"]["bootDiskProvisionedThroughput"] = 500
        line, assumptions = self.demand([tuned, rung("c4", HDB, 200)], 3)
        # The tuned rung counts 10,000 - 3,000 = 7,000 IOPS and 500 - 140
        # = 360 MiB/s per node, more than the 1,200 IOPS and 300 MiB/s of
        # the untuned 200 GB rung.
        self.assertEqual(
            line.demand,
            DiskDemand(
                capacity_gb=600,
                iops=21000,
                throughput_mibps=1080,
                provisioned_gib=600,
                provisioned_iops=30000,
                provisioned_throughput_mibps=1500,
            ),
        )
        self.assertEqual(assumptions, [])

    def test_storage_pool_rung_discloses_assumption(self) -> None:
        pooled = rung("n4", HDB, 100)
        pooled["storage"]["bootDiskStoragePools"] = [
            {"name": "boot-pool", "zone": "us-central1-a"}
        ]
        line, assumptions = self.demand([pooled], 2)
        # Pool boot disks still count against the Hyperdisk Balanced
        # quotas as the worst case.
        self.assertEqual(line.demand.capacity_gb, 200)
        self.assertEqual(
            assumptions,
            [
                Assumption(
                    Severity.WARN,
                    "ComputeClass cc rung 1",
                    "Counted the 100 GB boot disks in Hyperdisk Storage "
                    "Pools against the Hyperdisk Balanced quotas as the worst "
                    "case. The CLI does not evaluate Hyperdisk Storage Pool "
                    "quotas.",
                )
            ],
        )

    def test_missing_compute_class_raises(self) -> None:
        cluster = parse(plan_dict([("cc", 1)])).clusters[0]
        with self.assertRaisesRegex(PreflightError, "ComputeClass cc, which"):
            compute_class_demand(
                cluster, cluster.compute_classes[0], build_inventory([])
            )


class WorkloadDemandTest(unittest.TestCase):
    """Tests the volume demand of StatefulSet targets."""

    def demand(
        self,
        objects: Iterable[Mapping[str, Any]],
        entry: Mapping[str, Any],
    ) -> tuple[list[DemandLine], list[Assumption]]:
        """Returns the demand lines and assumptions of one workload entry."""
        cluster = parse(plan_dict(stateful_sets=[entry])).clusters[0]
        return workload_demand(
            cluster, cluster.workloads[0], build_inventory(objects)
        )

    def test_storage_pool_volumes_disclose_assumption(self) -> None:
        pooled = storage_class(
            "fast", type=HDB, storage_pools="projects/p/zones/z/storagePools/s"
        )
        lines, assumptions = self.demand(
            [pooled, database()],
            {"name": "db", "namespace": "default", "targetReplicas": 3},
        )
        # Pool volumes still count against the Hyperdisk Balanced quotas.
        self.assertEqual(lines[0].demand.capacity_gb, 300)
        self.assertEqual(
            assumptions,
            [
                Assumption(
                    Severity.WARN,
                    "StatefulSet default/db claim data",
                    "Counted the 100 GiB volumes of StorageClass fast in "
                    "Hyperdisk Storage Pools against the Hyperdisk Balanced "
                    "quotas as the worst case. The CLI does not evaluate "
                    "Hyperdisk Storage Pool quotas.",
                )
            ],
        )

    def test_target_replicas_override_manifest_replicas(self) -> None:
        lines, assumptions = self.demand(
            [FAST_CLASS, database()],
            {"name": "db", "namespace": "default", "targetReplicas": 5},
        )
        self.assertEqual(len(lines), 1)
        # 5 replicas x 100 GiB at 6,000 IOPS and 250 MiB/s: 5 x (6,000 -
        # 3,000) = 15,000 IOPS and 5 x (250 - 140) = 550 MiB/s.
        self.assertEqual(
            lines[0].demand,
            DiskDemand(
                capacity_gb=500,
                iops=15000,
                throughput_mibps=550,
                provisioned_gib=500,
                provisioned_iops=30000,
                provisioned_throughput_mibps=1250,
            ),
        )
        self.assertEqual(
            (lines[0].kind, lines[0].name), ("StatefulSet", "default/db")
        )
        self.assertTrue(
            lines[0].basis.startswith(
                "5 x 100 GiB data volumes (StorageClass fast: "
            )
        )
        self.assertEqual(assumptions, [])

    def test_manifest_replicas_apply_without_override(self) -> None:
        lines, _ = self.demand(
            [FAST_CLASS, database()], {"name": "db", "namespace": "default"}
        )
        # 2 manifest replicas x (6,000 - 3,000) IOPS = 6,000 IOPS.
        self.assertEqual(lines[0].demand.capacity_gb, 200)
        self.assertEqual(lines[0].demand.iops, 6000)

    def test_pre_provisioned_claims_add_no_demand(self) -> None:
        workload = stateful_set("db", "", "100Gi", replicas=2)
        lines, assumptions = self.demand(
            [workload], {"name": "db", "namespace": "default"}
        )
        self.assertEqual((lines, assumptions), ([], []))

    def test_missing_workload_raises(self) -> None:
        with self.assertRaisesRegex(
            PreflightError, "StatefulSet default/db, which is missing"
        ):
            self.demand([FAST_CLASS], {"name": "db", "namespace": "default"})


class ClaimPerformanceTest(unittest.TestCase):
    """Tests VolumeAttributesClass overrides of StorageClass performance."""

    def performance(
        self, *extra: Mapping[str, Any], name: str | None = None
    ) -> tuple[int | None, int | None, str, list[Assumption]]:
        """Returns the claim performance of the db StatefulSet."""
        inventory: Inventory = build_inventory(
            [FAST_CLASS, database(name), *extra]
        )
        workloads = list(inventory.workloads.values())
        self.assertEqual(len(workloads), 1)
        workload = workloads[0]
        return claim_performance(
            inventory,
            workload.claims[0],
            inventory.storage_classes["fast"],
            "scope",
        )

    def test_storage_class_performance_without_attributes_class(self) -> None:
        self.assertEqual(self.performance(), (6000, 250, "", []))

    def test_partial_attributes_class_keeps_storage_class_throughput(
        self,
    ) -> None:
        silver = attributes_class(
            "silver", "pd.csi.storage.gke.io", iops="9000"
        )
        self.assertEqual(
            self.performance(silver, name="silver"),
            (9000, 250, ", VolumeAttributesClass silver", []),
        )

    def test_other_driver_attributes_class_is_ignored(self) -> None:
        other = attributes_class(
            "other", "example.com/csi", iops="9000", throughput="900Mi"
        )
        self.assertEqual(
            self.performance(other, name="other"), (6000, 250, "", [])
        )


class AggregateByRegionTest(unittest.TestCase):
    """Tests the per-project and per-region demand totals."""

    def setUp(self) -> None:
        raw = plan_dict([("cc", 2)])
        raw["clusters"].append(
            {
                "name": "eu-cluster",
                "region": "europe-west4",
                "computeClasses": [{"name": "cc", "targetNodes": 1}],
            }
        )
        self.plan = parse(raw)
        self.inventory = build_inventory(
            [compute_class("cc", rung("n4", HDB, 100))]
        )

    def test_regions_without_demand_report_zero(self) -> None:
        self.assertEqual(
            aggregate_by_region(self.plan, []),
            {
                ("example-project", "us-central1"): DiskDemand(),
                ("example-project", "europe-west4"): DiskDemand(),
            },
        )

    def test_totals_sum_lines_per_region(self) -> None:
        lines, assumptions = compute_demand(self.plan, self.inventory)
        totals = aggregate_by_region(self.plan, lines)
        self.assertEqual(
            {key: total.capacity_gb for key, total in totals.items()},
            {
                ("example-project", "us-central1"): 200,
                ("example-project", "europe-west4"): 100,
            },
        )
        # 2 nodes x 3,600 default IOPS of a 100 GB boot disk.
        self.assertEqual(
            totals[("example-project", "us-central1")].provisioned_iops, 7200
        )
        self.assertEqual(assumptions, [])


if __name__ == "__main__":
    unittest.main()
