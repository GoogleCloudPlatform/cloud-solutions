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
  Persistent Disk (`pd-balanced`). GKE supply conservation admission webhooks
  actively reject Hyperdisk boot disks on Gen 2 machines.
- **CRD Field Contract (`cloud.google.com/v1` `ComputeClass`)**: Follow the
  official
  [GKE ComputeClass CRD reference](https://docs.cloud.google.com/kubernetes-engine/docs/reference/crds/computeclass)
  (or inspect live cluster definitions via `kubectl explain computeclass.spec`).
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

### Avoiding SAN Single Point of Failure (SAN SPOF)

- Do not configure `pd-balanced` as a resilient fallback for `pd-ssd` during
  zonal storage incidents. Both share the underlying SAN infrastructure.
  Hyperdisk decouples storage throughput and provides architectural
  independence.

## 2. Cost Optimization

### Decoupling IOPS from Raw Storage Capacity

- On legacy Persistent Disk, provisioned IOPS scales strictly with capacity
  (e.g., a 10 GiB disk yields only ~60 IOPS, prompting over-provisioning).
- Hyperdisk Balanced allows decoupling IOPS and throughput from volume size. Use
  `VolumeAttributesClass` to declare required IOPS independently of disk
  gigabytes, reducing idle storage cost by 30% to 45%.

### Automated Capacity Rebalancing

- Enable `activeMigration: optimizeRulePriority: true` on all ComputeClasses.
  This ensures workloads do not stay stranded indefinitely on expensive or
  legacy fallback instances once regional inventory recovers.

### Ephemeral Local SSD Scratch Spillover

- When dedicated Local SSD hardware is unavailable or exhausted, employ
  `emptyDir` scratch spillover onto boot disks or provisioned Hyperdisks rather
  than maintaining idle static node pool reservations.

## 3. Security

### Uniform Customer-Managed Encryption Keys (CMEK)

- Maintain uniform Cloud KMS encryption key policies across Persistent Disk and
  Hyperdisk volumes using `parameters.disk-encryption-kms-key` in the dynamic
  `StorageClass` (`pd.csi.storage.gke.io`) and optional
  `spec.priorities[].storage.bootDiskKMSKey` on `ComputeClass` priorities for
  node boot disks.

### Custom VM Shape & Catalog-Driven Memory Sizing

- Avoid non-standard memory-to-vCPU ratios on custom machine shapes.
  Non-standard configurations trigger Compute Engine Error 400 volume attachment
  rejections on allowlisted Gen 2 nodes.
- Never assume all Compute Engine `-standard` machine families provide
  `4 GiB/vCPU`. For example, `c4-standard-4` and `c4d-standard-4` provide
  `15 GiB` (`15360 MiB`), and `c4-standard-2` provides `7 GiB` (`7168 MiB`).
  Setting `minCores: 4` with `minMemoryGb: 16` silently disqualifies
  `c4-standard-4` and bypasses any `c4-standard-4` reservation.
- Always derive `minCores`, `minMemoryGb`, and reservation parity from live
  `gcloud compute machine-types list`/`describe` and
  `gcloud compute reservations list` JSON (using `jq` queries against the cached
  catalog files) before running server-side dry-run validation.
- Match Compute Engine reservation `specificReservationRequired` to
  `ComputeClass` `reservations.affinity`: use `Specific` only with
  `specificReservationRequired: true`, and use `AnyThenFail` or
  `AnyBestEffort` with `specificReservationRequired: false`.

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
  filesystem. Note that `volumeAttributesClassName` must be applied to bound
  claims to avoid initial creation parameter validation collisions.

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
