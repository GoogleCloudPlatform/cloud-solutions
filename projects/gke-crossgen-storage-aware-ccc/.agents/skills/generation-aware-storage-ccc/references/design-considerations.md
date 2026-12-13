# Design Considerations & Well-Architected Invariants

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

This document outlines key architecture decisions and invariants for
generation-aware GKE compute and storage provisioning.

## 1. Reliability

### Boot Disk Asymmetry Compliance

- **Gen 4 Architecture (`c4`, `c4a`, `c4d`, `n4`, `n4a`, `n4d`)**: Discontinued
  legacy Persistent Disk (`pd-*`) support; exclusively requires Hyperdisk
  (`hyperdisk-balanced`). Never configure `pd-balanced`, `pd-ssd`, or
  `pd-standard` on Gen 4 priorities in any cluster mode.
- **Gen 2 Architecture (`n2`, `n2d`, `c2`, `c2d`, `m2`, `e2`)**: Defaults to
  Persistent Disk (`pd-balanced`). Compute Engine and GKE admission validation
  reject Hyperdisk boot disks on Gen 2 machines.
- **CRD Field Contract (`cloud.google.com/v1` `ComputeClass`)**: Follow the
  official
  [GKE ComputeClass CRD reference](https://docs.cloud.google.com/kubernetes-engine/docs/reference/crds/computeclass)
  (or inspect live cluster definitions using `kubectl explain computeclass.spec`).
  Configure boot disk type with the flat field
  `spec.priorities[].storage.bootDiskType` (never nested
  `storage.bootDisk.diskType`), and configure image streaming under
  `spec.nodePoolConfig.imageStreaming.enabled` (never top-level
  `spec.imageStreaming`). For dynamic CSI storage parameters, see the
  [Compute Engine Persistent Disk CSI Driver guide](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/persistent-volumes/gce-pd-csi-driver).
- **GKE Standard (with NAP) Rule**: Priority entries targeting Gen 4 must
  explicitly declare `storage.bootDiskType: hyperdisk-balanced`. Priority
  entries targeting Gen 2 must explicitly declare
  `storage.bootDiskType: pd-balanced`.
- **GKE Autopilot Rule (Warden `custom-compute-class-limitation`)**: On GKE
  Autopilot clusters, GKE Warden restricts explicit `storage.bootDiskType`
  values to `pd-balanced` and rejects explicit `hyperdisk-balanced` at admission
  time, without cross-checking Gen 4 hardware compatibility. Omit
  `storage.bootDiskType` on Gen 4 (`c4`, `n4`, etc.) and Hyperdisk-backed
  priorities so Autopilot selects `hyperdisk-balanced` automatically based on
  the provisioned node. For Gen 2 (`n2`) priorities, either omit
  `storage.bootDiskType` or set `pd-balanced`.

### Late Binding Stateful PVCs (`WaitForFirstConsumer`)

- StorageClasses must configure `volumeBindingMode: WaitForFirstConsumer` with
  `parameters.use-allowed-disk-topology: "true"`.
- Setting `WaitForFirstConsumer` delays disk volume creation until the pod is
  assigned to a specific node. This guarantees that the volume is provisioned
  with the storage technology (Hyperdisk vs. Persistent Disk) supported by the
  target node generation, preventing `ContainerCreating` hangs and zone-mismatch
  deadlocks.

### Avoid correlated quota and zonal storage failure domains

- Do not rely on `pd-balanced` as a quota or resilience fallback for `pd-ssd`.
  Both disk types draw from the same regional `SSD-TOTAL-GB` quota pool and
  share the same zonal failure domain.
- Pre-provision separate regional capacity quota headroom (`HDB-TOTAL-GB` and
  `SSD-TOTAL-GB`) and zonal performance quota headroom
  (`HDB-TOTAL-IOPS-per-project-zone` and
  `HDB-TOTAL-THROUGHPUT-per-project-zone`) before scale-out.
- Use multi-zone application replication (or
  `hyperdisk-balanced-high-availability` within a Hyperdisk-only ladder) for
  zonal storage resilience.

## 2. Cost Optimization

### Decoupling IOPS from Raw Storage Capacity

- On legacy Persistent Disk, provisioned IOPS scales strictly with capacity
  (for example, a 10 GiB disk yields only ~6 IOPS/GiB on `pd-balanced`,
  prompting disk size over-provisioning).
- Hyperdisk Balanced includes a free baseline of 3,000 IOPS and 140 MiB/s per
  volume and bills additional IOPS and throughput independently of GiB
  capacity (within `MAX(140, IOPS / 256)` to `MIN(2,400, IOPS / 4)` MiB/s),
  using `VolumeAttributesClass` to match workload targets without capacity bloat.
- Hyperdisk charges continue while volumes remain detached, so clean up
  detached fallback PVCs and temporary CSI snapshots (`CLEANUP_SNAPSHOT=true` in
  automated loops).

### Workload-aware capacity rebalancing (stateless vs. stateful)

- **Stateless `ComputeClass` resources:** Enable
  `activeMigration.optimizeRulePriority: true` so Cluster Autoscaler drains
  fallback nodes and promotes pods back to preferred tiers when inventory
  recovers.
- **Stateful `ComputeClass` resources:** Omit `activeMigration` or set
  `optimizeRulePriority: false`. `activeMigration` performs no application-level
  health checks (such as replication lag or consensus quorum), stalls on
  restrictive `PodDisruptionBudget` rules, and cannot attach bound `pd-balanced`
  PVCs to Gen 4 nodes (emitting recurring `NotTriggerScaleUp` events).
- **Scheduled Day-2 stateful promotion:** Pair stateful `ComputeClass`
  resources with an in-cluster Day-2 Rebalancer CronJob that verifies
  `PodDisruptionBudget` headroom (`disruptionsAllowed >= 1`) and application
  health hooks, skips CSI snapshots on same-storage, same-zone moves (`n4` to
  `c4` on `hyperdisk-balanced`), and uses CSI `VolumeSnapshot` hydration across
  disk families (`pd-balanced` on `n2` to `hyperdisk-balanced` on `c4`/`n4`).

### Ephemeral Local SSD Scratch Spillover

- When dedicated Local SSD hardware is unavailable or exhausted, employ
  `emptyDir` scratch spillover onto boot disks or provisioned Hyperdisks rather
  than maintaining idle static node pool reservations.

## 3. Security

### Uniform Customer-Managed Encryption Keys (CMEK)

- Boot-disk CMEK (`spec.priorities[].storage.bootDiskKMSKey`) cannot be enabled
  or modified on an existing GKE node pool after creation. Configure
  `bootDiskKMSKey` on every priority rule and `parameters.disk-encryption-kms-key`
  on the dynamic `StorageClass` (`pd.csi.storage.gke.io`) before Day-0
  deployment.
- Grant the Compute Engine Service Agent
  `roles/cloudkms.cryptoKeyEncrypterDecrypter` on the Cloud KMS key so Persistent
  Disk, Hyperdisk, and CSI `VolumeSnapshot` hydration succeed across zones and
  generations.

### Declarative shape and scale-out governance

- Prevent unauthorized cross-generation sprawl by setting
  `whenUnsatisfiable: DoNotScaleUp` on `ComputeClass` ladders paired with a
  Compute Engine custom organization policy constraint on
  `compute.googleapis.com/Instance` using a CEL condition on
  `resource.machineType`.

### Custom VM shape, catalog sizing, and reservation parity

- Adhere strictly to series-specific custom VM shape rules to avoid Compute
  Engine provisioning errors: C4 does not support custom shapes, N4 supports
  2–8 GB/vCPU, and N2/E2 support 0.5–8 GB/vCPU.
- Never assume all Compute Engine `-standard` machine families provide
  `4 GiB/vCPU`. For example, `c4-standard-4` and `c4d-standard-4` provide
  `15 GiB` (`15360 MiB`), and `c4-standard-2` provides `7 GiB` (`7168 MiB`).
  Setting `minCores: 4` with `minMemoryGb: 16` silently disqualifies
  `c4-standard-4` and bypasses any `c4-standard-4` reservation.
- Always derive `minCores`, `minMemoryGb`, and reservation parity from live
  `gcloud compute machine-types list`/`describe` and
  `gcloud compute reservations list` JSON (using `jq` queries against the cached
  catalog files) before running server-side dry-run validation.
- Match Compute Engine reservation `specificReservationRequired` and cluster
  version to `ComputeClass` `reservations.affinity`:
    - Use `Specific` only with `specificReservationRequired: true`.
    - Use `AnyThenFail` (GKE `1.36.0-gke.3204000` or later) with
      `specificReservationRequired: false` to cascade directly to the next
      priority rule when reservations are exhausted.
    - Use `AnyBestEffort` only when same-tier unreserved on-demand fallback is
      desired before advancing down the ladder.
    - Omit `reservations` on Spot priority tiers (`spot: true`) because Spot VMs
      cannot consume reservations.
- **Reservation discovery lag:** GKE Cluster Autoscaler caches Compute Engine
  reservation metadata and can take up to 1 hour to discover a newly created
  reservation. Create reservations at least 1 hour before workload cutover.

## 4. Performance Optimization

### Dynamic Live IOPS Tuning vs Initial Provisioning

- **Initial Volume Creation (`CreateVolume`)**: Handled by `StorageClass` with
  `volumeBindingMode: WaitForFirstConsumer`. Storage creation parameters (such
  as `provisioned-iops-on-create` or `provisioned-throughput-on-create`) apply
  during volume creation.
- **Day-2 Dynamic Modification (`ModifyVolume`)**: Utilize declarative
  Kubernetes `VolumeAttributesClass` (VAC) to modify performance attributes on
  already-bound Hyperdisk PVCs (`pd.csi.storage.gke.io`). The CSI driver
  modifies performance live without requiring pod restarts or unmounting the
  filesystem. Apply `volumeAttributesClassName` only to bound claims to avoid
  initial creation parameter validation collisions.
- **Hyperdisk Balanced Modification Cooldowns and VM Caps**: Compute Engine
  enforces separate 4-hour cooldowns per disk between IOPS modifications and
  between throughput modifications (returning rate-limit errors if exceeded),
  limits volume size changes to twice per 4-hour window, and requires up to 15
  minutes for performance changes to take effect (during which performance SLAs
  do not apply). Reserve VAC updates for planned scaling, size throughput
  profiles to the smallest Gen 4 machine shape in the ComputeClass ladder (for
  example, `240Mi` fits both 4-vCPU `n4` and `c4` instances), and stay within
  `MAX(140, IOPS / 256)` to `MIN(2,400, IOPS / 4)` MiB/s.

### GKE Persistent Disk CSI Driver Volume Modification Contract

Dynamic volume parameter modification in GKE relies on `pd.csi.storage.gke.io`
(see upstream
[`pkg/parameters/parameters.go#L305-L342`](https://github.com/kubernetes-sigs/gcp-compute-persistent-disk-csi-driver/blob/master/pkg/parameters/parameters.go#L305-L342)).
The driver strictly evaluates the following three parameter keys in
`VolumeAttributesClass`:

| Parameter    | Type           | Example                | Description                                            |
| :----------- | :------------- | :--------------------- | :----------------------------------------------------- |
| `iops`       | Integer string | `"6000"`               | Provisioned IOPS for Hyperdisk volumes.                |
| `throughput` | String         | `"140Mi"`              | Provisioned throughput in MiB/s for Hyperdisk volumes. |
| `type`       | String         | `"hyperdisk-balanced"` | Target disk type modification.                         |

> [!IMPORTANT]
>
> Do not use `provisioned-iops` or `provisioned-throughput` in a
> `VolumeAttributesClass`. The CSI driver rejects unknown keys with an
> `InvalidArgument` error.
