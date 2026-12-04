# Hyperdisk Balanced quota metrics and worst-case sizing

<!--
  Disabling markdownlint MD029 to provide explicit ordering to avoid
  confusing the LLM.
-->
<!-- markdownlint-disable MD029 -->

<!--
    Disabling markdownlint MD030 to allow the list overflowing to numbers
    >=10.
-->
<!-- markdownlint-disable MD030 -->

Use this reference in Steps 1 and 2 to map Hyperdisk Balanced quota names
across tools, read and replay quota snapshots, explain the worst-case sizing
that the `scripts/hyperdisk_preflight.py` command-line interface (CLI)
calculates, and interpret capacity findings.

## Contents

- [Quota metric names](#quota-metric-names)
- [Read live quota](#read-live-quota)
- [Quota snapshot format](#quota-snapshot-format)
- [Worst-case sizing formulas](#worst-case-sizing-formulas)
- [Capacity validator rules](#capacity-validator-rules)
- [Add a validator](#add-a-validator)

## Quota metric names

Compute Engine reports the regional and zonal Hyperdisk Balanced quotas for
capacity in gigabytes (GB), input/output operations per second (IOPS), and
throughput in mebibytes per second (MiB/s) under different names in each tool:

| Dimension | `gcloud compute regions describe` metric | Cloud Quotas quota ID | Observed Cloud Monitoring `quota_metric` label | Unit |
| --- | --- | --- | --- | --- |
| Capacity | `HDB_TOTAL_GB` | `HDB-TOTAL-GB-per-project-region` | `compute.googleapis.com/hyperdisk_balanced_total_storage` | GB |
| IOPS | `HDB_TOTAL_IOPS` | `HDB-TOTAL-IOPS-per-project-region` | `compute.googleapis.com/hyperdisk_balanced_total_provisioned_iops` | IOPS |
| Throughput | `HDB_TOTAL_THROUGHPUT` | `HDB-TOTAL-THROUGHPUT-per-project-region` | `compute.googleapis.com/hyperdisk_balanced_total_provisioned_throughput` | MiB/s |
| Zonal IOPS | None | `HDB-TOTAL-IOPS-per-project-zone` | `compute.googleapis.com/hyperdisk_balanced_total_provisioned_iops` | IOPS |
| Zonal throughput | None | `HDB-TOTAL-THROUGHPUT-per-project-zone` | `compute.googleapis.com/hyperdisk_balanced_total_provisioned_throughput` | MiB/s |

Apply the following rules when you read these quotas:

- Planning documents sometimes call the capacity quota
  `HYPERDISK_BALANCED_GB`. Compute Engine reports it as `HDB_TOTAL_GB`, and
  the CLI accepts both names in quota snapshots.
- The public quota documentation lists only the short names `HDB-TOTAL-GB`,
  `HDB-TOTAL-IOPS`, and `HDB-TOTAL-THROUGHPUT`. The full Cloud Quotas quota
  IDs and the Cloud Monitoring labels in the table are observed values.
  Confirm them with `gcloud quotas info list` and Metrics Explorer. The CLI
  logs a warning when Cloud Quotas returns none of these quota IDs.
- Compute Engine counts each unit of the disk `sizeGb` field as one quota GB,
  so 81,920 GB of quota holds 80 tebibytes (TiB) of disks.
- Starting limits vary by project and region. Observed values range from
  500 GB to 80 TiB (81,920 GB). Because these values are observed behavior
  rather than documented defaults, always use the live limit instead of an
  assumed value.
- Hyperdisk Balanced High Availability volumes consume `HDB_TOTAL_GB` at twice
  their size. Their IOPS and throughput above the baseline count once, not
  twice.
- Compute Engine and Cloud Quotas label the regional and zonal throughput
  quotas in megabytes per second (MB/s), the unit of the
  `provisionedThroughput` disk field. The Hyperdisk documentation expresses
  the same values in MiB/s, so the CLI reports them in MiB/s and compares them
  without a unit conversion.
- The first 3,000 IOPS and 140 MiB/s of throughput of each volume are free
  baseline performance that does not count against the IOPS and throughput
  quotas.
- The Compute Engine quota documentation describes the IOPS and throughput
  quotas as limits for all Hyperdisk Balanced disks in a zone, and
  `gcloud compute regions describe` can also report them for a region, so the
  CLI checks both. The zonal quota IDs end in `-per-project-zone`, with
  observed limits such as 6,000,000 IOPS and 2,000,000 MB/s per zone. Always
  use the live zonal limits. A plan does not name the zones of its nodes, so the
  CLI evaluates the worst case: all the regional IOPS and throughput demand,
  with the safety headroom, lands in the busiest zone, and the smallest zonal
  limit of the region applies. Spreading the nodes across zones avoids a
  breach of this worst case.

Verify the current definitions in the
[Compute Engine disk quotas](https://docs.cloud.google.com/compute/resource-usage#disk_quota),
[Hyperdisk Balanced](https://docs.cloud.google.com/compute/docs/disks/hd-types/hyperdisk-balanced),
[Hyperdisk Balanced High Availability](https://docs.cloud.google.com/compute/docs/disks/hd-types/hyperdisk-balanced-ha),
and
[ComputeClass storage](https://docs.cloud.google.com/kubernetes-engine/docs/reference/crds/computeclass#storage)
documentation.

## Read live quota

Run the following read-only commands for each project and region in the plan:

```bash
gcloud compute regions describe "<region>" \
  --project="<project-id>" \
  --format=json

gcloud quotas info list \
  --service=compute.googleapis.com \
  --project="<project-id>" \
  --format=json

gcloud compute disks list \
  --project="<project-id>" \
  --filter="type~hyperdisk-balanced" \
  --format=json
```

Some projects do not report the Hyperdisk Balanced metrics in the
`gcloud compute regions describe` output. In `--live` mode, the CLI runs
`gcloud quotas info list` and `gcloud compute disks list` once for each
project, because both list every location of the project, and applies the
following rules:

- For each regional metric that `gcloud compute regions describe` omits, the
  CLI reads the limit from the Cloud Quotas `dimensionsInfos` entry for the
  region, or from the default entry without dimensions that lists the region
  in `applicableLocations`. A default entry without `applicableLocations`
  applies to every other region. The current usage sums the `sizeGb` of the
  Hyperdisk Balanced disks in the region, and the `provisionedIops` and
  `provisionedThroughput` above the free per-volume baseline.
- For the zonal IOPS and throughput quotas, the CLI reads the limit of each
  zone of the region that the entries list in `applicableLocations`. A
  zone-specific entry overrides the default entry that lists the zone, and the
  report shows the smallest limit with its source. The current usage is the
  usage of the busiest zone. A Hyperdisk Balanced High Availability disk counts
  in full in both of its replica zones, because its zonal split is unknown.
- A limit of `-1` means unlimited. The JSON form of the Cloud Quotas API omits
  an int64 value of 0, so the CLI reads an entry without a value as a limit of
  0 and logs a warning. A zero override for a region or zone never falls back
  to a larger default.
- Disks in Hyperdisk Storage Pools count as standalone disks, and the CLI logs
  a warning, because storage pools have their own quotas and volumes in
  Advanced performance pools include no baseline performance.

If Cloud Quotas or the disk inventory lookup fails, the CLI keeps the
`gcloud compute regions describe` values. For an unreported `HDB_TOTAL_GB`, the
CLI then assumes the `--assumed-hdb-limit-gb` value, which defaults to
81,920 GB, with 0 GB of usage and reports `HDB-LIMIT-UNVERIFIED`. It reports
the zonal check as INFO.

## Quota snapshot format

The `--quota-snapshot-json` flag accepts files that contain one
`gcloud compute regions describe` JavaScript Object Notation (JSON) document or
a JSON list of documents. The CLI applies the following rules:

1.  The project comes from a `project` or `projectId` field, or from the
    `selfLink` field. Documents without a project apply to every project in the
    region.
2.  Each `quotas` entry has a `metric`, a `limit` where `-1` means unlimited, a
    `usage`, and an optional `source` label.
3.  Later files override earlier values for the same project and region, and
    project-specific values override region-wide values.

To supply a limit that `gcloud compute regions describe` omits, add a
supplemental document in a second file:

```json
{
  "project": "example-project",
  "region": "us-central1",
  "quotas": [
    {
      "metric": "HDB_TOTAL_GB",
      "limit": 20480,
      "usage": 1200,
      "source": "cloud quotas and disks list"
    }
  ]
}
```

In `--live` mode, the CLI writes the same format to `quota_snapshot.json` so
reviewers can replay the run offline. The format has no zonal limits, so
offline runs report the zonal check as INFO.

## Worst-case sizing formulas

The CLI calculates demand per cluster and sums it per project and region:

1.  **Boot disks:** For each ComputeClass priority rung, the effective boot disk
    type is the `storage.bootDiskType` of the rung, which must be
    `pd-balanced`, `pd-standard`, `pd-ssd`, or `hyperdisk-balanced`.
    Fourth-generation (Gen 4) machine series and other Hyperdisk-only machine
    series and machine types, such as A3 Ultra (`a3-ultragpu`), bare metal
    (`-metal`), Tensor Processing Unit (TPU) v6e (`ct6e`), and TPU7x
    (`tpu7x`), always use `hyperdisk-balanced`, even when the rung sets a
    Persistent Disk type.
    Rungs without `machineFamily`, `machineType`, or `bootDiskType` count as
    `hyperdisk-balanced`, and other machine series default to `pd-balanced`.
    The size is `bootDiskSize`, which defaults to 100 GB and must be at least
    10 GB. A rung that lists `nodepools` uses the boot disks of those existing
    node pools, which the manifests don't describe, so the CLI assumes a
    100 GB `hyperdisk-balanced` boot disk and reports a WARN assumption. Every
    node counts the largest Hyperdisk Balanced boot disk across the rungs:
    `targetNodes x max(boot disk GB)`.
2.  **Volumes:** Each StatefulSet replica provisions every volume claim
    template: `replicas x claim size`. The CLI rounds sizes up to whole
    gibibytes (GiB) and to the 4 GiB Hyperdisk Balanced minimum. A
    `type: dynamic` StorageClass of the
    [Persistent Disk CSI driver](https://github.com/kubernetes-sigs/gcp-compute-persistent-disk-csi-driver)
    counts as its `hyperdisk-type`. An unknown StorageClass, and a claim
    without a StorageClass when the manifests mark no default, count as
    `hyperdisk-balanced` with a WARN assumption. A StorageClass with the
    `storage-pools` parameter counts against the Hyperdisk Balanced quotas as
    the worst case, with a WARN assumption.
3.  **Performance:** The CLI uses the `iops` and `throughput` parameters of the
    `pd.csi.storage.gke.io` VolumeAttributesClass that a claim names in
    `volumeAttributesClassName`. If the manifests omit that class, the CLI
    reports a WARN assumption and uses the StorageClass. Without a
    VolumeAttributesClass, it uses `provisioned-iops-on-create` and
    `provisioned-throughput-on-create` when the StorageClass sets them, and the
    Compute Engine defaults for the rest. Like the Persistent Disk CSI driver,
    the CLI reads IOPS as a Kubernetes quantity, so `3k` means 3,000 IOPS, and
    throughput as bytes per second rounded up to whole MiB/s, so throughput
    needs a suffix such as `250Mi`. The CLI rejects a throughput without a
    suffix, which the driver would read as bytes per second. The defaults,
    where `x` is the size in GiB, are:
    - IOPS: `500x` up to 6 GiB, and above that `MIN(160,000, 6x + 3,000)` for
      Hyperdisk Balanced or `MIN(100,000, 6x + 3,000)` for Hyperdisk Balanced
      High Availability.
    - Throughput: 140 MiB/s up to 6 GiB and `MIN(2,400, 1.5x + 140)` MiB/s
      above.

    For boot disks, the CLI uses `storage.bootDiskProvisionedIops` and
    `storage.bootDiskProvisionedThroughput` when a rung sets them, and these
    defaults otherwise. GKE 1.37.2-gke.1803000 and later accept these fields,
    from 3,000 to 160,000 IOPS and from 140 to 2,400 MiB/s, only with
    `bootDiskType: hyperdisk-balanced`. The quotas exclude only the 3,000 IOPS
    and 140 MiB/s baseline of each volume, so an untuned 200 GiB boot disk
    counts 1,200 IOPS and 300 MiB/s against the performance quotas. Hyperdisk
    Storage Pools have their own quotas, which the CLI does not read. A rung
    that sets `storage.bootDiskStoragePools` counts as `hyperdisk-balanced`
    against the Hyperdisk Balanced quotas as the worst case, and the CLI
    reports a WARN assumption.
4.  **Headroom:** `required = ceil(raw demand x (1 + headroom / 100))`, with a
    default headroom of 20 percent.
5.  **Projection:** `projected usage = current usage + required`. A finite limit
    below the projected usage fails the check.
6.  **Quota increase request (QIR):** The preferred value rounds the projected
    usage up to the next 1,024 GB, 10,000 IOPS, or 1,000 MiB/s.

The CLI treats `targetNodes` and replicas as net-new demand, which
deliberately overestimates demand when part of the fleet already exists.

For example, the `fail-80tib-breach.yaml` scenario sizes
`300 x 200 GB + 20 x 1,024 GB = 80,480 GB` of raw demand. The 20 percent
headroom raises it to 96,576 GB, and the 4,096 GB in use projects 100,672 GB
against the 81,920 GB limit, so the CLI requests 101,376 GB.

## Capacity validator rules

The `check_regional_hyperdisk_80tib_ceiling` validator reports the following
findings:

| Rule ID | Severity | Meaning |
| --- | --- | --- |
| `HDB-CAPACITY-CEILING` | PASS or FAIL | Projected capacity usage fits the regional limit, or exceeds it and generates a QIR. |
| `HDB-LIMIT-UNVERIFIED` | WARN | The quota source did not report `HDB_TOTAL_GB`, so the CLI assumed the `--assumed-hdb-limit-gb` value, which defaults to 81,920 GB. |
| `HDB-DEFAULT-CEILING-EXCEEDED` | INFO | The projection exceeds 81,920 GB but fits a raised limit. Projects that keep the commonly observed limit need the same increase. |
| `HDB-PERFORMANCE-QUOTA` | PASS, INFO, or FAIL | Regional IOPS or throughput demand: PASS for an unlimited quota, INFO for an unreported quota, and PASS or FAIL against a finite limit. |
| `HDB-ZONAL-PERFORMANCE-QUOTA` | PASS, INFO, or WARN | Worst-case zonal IOPS or throughput demand, which assumes that all the regional demand with headroom lands in the busiest zone: PASS for an unlimited quota or a projection within the smallest zonal limit, INFO for unreported zonal limits, and WARN when the projection exceeds the limit. The CLI generates no QIR, because the plan does not name zones. |
| `HDB-SIZING-ASSUMPTION` | WARN | A referenced StorageClass is missing, so the CLI assumed Hyperdisk Balanced volumes, or a referenced VolumeAttributesClass is missing, so the CLI used the StorageClass performance. |

The `zonalQuotaChecks` list of `preflight_report.json` holds one entry for each
project, region, and zonal metric. Each entry has the fields of a `quotaChecks`
entry with the following differences:

- `quotaId` is the zonal quota ID.
- `limit` is the smallest zonal limit of the region, `-1` for unlimited, or
  `null` when the quota source reports no zonal limits.
- `usage` is the current usage of the busiest zone, which `usageZone` names.
- `zones` lists the zones of the region that Cloud Quotas reports.

## Add a validator

The CLI runs every validator in the `VALIDATORS` registry in registration
order. To add a check, complete the following steps:

1.  Create a module in the `scripts/preflight/validators/` package with a
    function that accepts a `PreflightContext` and returns a `ValidatorResult`
    with findings and optional quota requests. Besides the demand lines and
    quota checks, the context exposes the parsed manifests in its `inventory`
    field for checks that inspect ComputeClasses, StorageClasses, or
    workloads.
2.  Decorate the function with `@register_validator(title)` from
    `preflight.registry`.
3.  Import the module in `scripts/preflight/validators/__init__.py`. The import
    order sets the report order.
4.  Add unit tests in a `scripts/tests/<module>_test.py` file.

The reports, the QIR script, and the comma-separated values (CSV) payload
include the findings and requests of the new validator without other changes.
