---
name: generation-aware-storage-ccc
description: >-
  Implements Design for Flexibility and Efficiency (DFE) across GKE clusters
  by designing resilient compute fallback priority ladders and late-binding
  dynamic storage. Protects workloads against regional capacity stockouts,
  machine shortages, and stateful volume attachment failures. Use when
  designing flexible GKE infrastructure, planning for capacity stockouts and
  machine availability, or configuring ComputeClasses and dynamic StorageClasses.
---

# Generation-aware storage provisioning for GKE ComputeClass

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

## Purpose

Automate the design, generation, and validation of generation-aware Google
Kubernetes Engine (GKE) `ComputeClass`, dynamic `StorageClass`, and
`VolumeAttributesClass` resources to prevent node stockouts, boot disk admission
rejections, and stateful volume attachment deadlocks during cross-generational
fallbacks.

> [!NOTE]
>
> `ComputeClass` is implemented as part of the GKE Node Auto-Provisioning (NAP)
> feature and is supported across both GKE Autopilot and GKE Standard clusters
> (with NAP enabled). Boot disk configuration differs by operating mode: GKE
> Standard requires explicit per-priority `storage.bootDiskType` asymmetry
> (`hyperdisk-balanced` on Gen 4, `pd-balanced` on Gen 2), whereas GKE Autopilot
> requires omitting `storage.bootDiskType` on Gen 4 and Hyperdisk-backed
> priorities so Autopilot selects `hyperdisk-balanced` automatically and passes
> GKE Warden admission.

## When to use this skill

Trigger on:

- "Help design GKE infrastructure for my workloads with flexibility, efficiency,
  and capacity stockouts in mind"
- "How do I protect my GKE cluster against regional machine shortages and
  capacity stockouts?"
- "Set up automated compute fallback on my GKE cluster so my pods don't get
  stuck pending"
- "Implement Design for Flexibility and Efficiency (DFE) for my GKE cluster"
- "Configure storage and compute so stateful workloads can run flexibly across
  different machine types"
- "Configure ComputeClass priority fallback and generation-aware storage
  provisioning"

## Prerequisites

- `kubectl` version 1.30 or later and `gke-gcloud-auth-plugin`.
- Google Cloud CLI (`gcloud`) version 480.0.0 or later with an active
  authenticated account and project configured.
- `jq` version 1.6 or later (used for cluster assessment JSON assembly and
  compact Compute Engine machine catalog queries).
- Active target GKE cluster context configured in `kubectl`.
- Path to directory for generated GKE manifests (configurable through user
  prompt; defaults to `/tmp/gke-crossgen-manifests/<cluster-name>/`).
- For detailed authentication setup, project selection, and kubeconfig
  connection commands, refer to
  [references/prerequisites.md](references/prerequisites.md).

## Assets and references

All relative `assets/`, `references/`, and `scripts/` paths below are relative
to `SKILL_DIR` (the directory containing this `SKILL.md`, for example
`.agents/skills/generation-aware-storage-ccc`).

### Assets (`assets/`)

- `assets/storageclass-dynamic.yaml`: Dynamic late-binding `StorageClass` with
  `WaitForFirstConsumer` and topology parameters.
- `assets/monitoring-dashboard.json`: Cluster-scoped Cloud Monitoring custom
  dashboard template tracking machine-type fallback, node and pod latencies,
  disk IOPS and throughput by storage type, GKE 1.37+ `ComputeClass` autoscaler
  metrics, and `VolumeBinding` and `NotTriggerScaleUp` logs.

> [!NOTE]
>
> `ComputeClass` manifests are synthesized dynamically in Step 3 from the live
> Compute Engine machine catalog and discovered reservations—not copied from
> static templates—so `minCores`, `minMemoryGb`, and boot disk settings always
> match the target zone and cluster mode.

### References (`references/`)

- `references/prerequisites.md`: Step-by-step instructions for `gcloud`
  authentication, project selection, and GKE `kubeconfig` setup.
- `references/design-considerations.md`: Architecture rules covering boot disk
  asymmetry, correlated quota pools, workload-aware rebalancing (stateless vs.
  stateful), custom shape limits, reservation parity, and CMEK.
- `references/observability-queries.md`: Cloud Monitoring, Cloud Logging, and
  PromQL queries for CSI latency, NAP tracking, `ComputeClass` fallback status,
  startup latencies, and `VolumeBinding` diagnostics.
- Project `README.md`: Deployment guide for simulating regional stockouts,
  demonstrating live IOPS tuning, and verifying fallback with the Kafka testbed
  workload (`demo/kafka-cluster.yaml`).
- Official GKE documentation:
  [About custom ComputeClasses](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/about-custom-compute-classes),
  [Best practices for ComputeClasses](https://docs.cloud.google.com/kubernetes-engine/docs/best-practices/computeclasses),
  [Troubleshooting custom ComputeClasses](https://docs.cloud.google.com/kubernetes-engine/docs/troubleshooting/custom-computeclass),
  and
  [ComputeClass CustomResourceDefinition](https://docs.cloud.google.com/kubernetes-engine/docs/reference/crds/computeclass)
  (inspect live cluster fields with `kubectl explain computeclass.spec`).

## Safety and Isolation Guardrails

> [!CAUTION]
>
> **STRICT REPOSITORY IMMUTABILITY & DISCOVERY SCOPE:**
>
> - Discovery is strictly **GKE cluster discovery** using `kubectl` and
>   `gcloud`. Live cluster state is the sole source of truth.
> - The repository tree (`projects/`, `.agents/`, etc.) is **strictly
>   read-only** during skill execution.
> - **Never** write, create, copy, or synchronize generated manifests, logs, or
>   directories into `projects/` or the skill folder.
> - **Never** modify, overwrite, or update files in `assets/`, `references/`,
>   `scripts/`, or `SKILL.md` during execution.
> - **No in-place editing or diff churn:** Never use `edit_file` on generated
>   manifests. Always create them cleanly in a single operation using
>   `write_file` directly into `${TARGET_OUTPUT_DIR}`. Never copy asset files
>   into output directories to edit them.
> - All outputs must reside **exclusively** in the local target directory
>   (`/tmp/gke-crossgen-manifests/<cluster-name>/` or an explicit user path
>   outside the repository).

## Procedure

### Step 0 — Pre-flight environment and context verification

Before running cluster assessment or generating manifests, verify environment
readiness:

1. Verify Google Cloud authentication and active project:

    ```bash
    gcloud config get-value project
    ```

    If empty or unauthenticated, prompt the user for their Google Cloud project
    ID and instruct them to authenticate per
    [references/prerequisites.md](references/prerequisites.md).

2. Verify GKE cluster reachability in `kubeconfig`:

    ```bash
    kubectl config current-context
    kubectl cluster-info
    ```

    If the context is missing, invalid, or unreachable, prompt the user for the
    GKE cluster name and region/zone, then fetch credentials:

    ```bash
    gcloud container clusters get-credentials <CLUSTER_NAME> --region <REGION> --project <PROJECT_ID>
    ```

### Step 1 — Cluster discovery & assessment summary

1. Resolve `SKILL_DIR` (the directory containing this `SKILL.md`) and execute
   the summary collector script:

    ```bash
    SKILL_DIR=".agents/skills/generation-aware-storage-ccc"
    bash "${SKILL_DIR}/scripts/assess_cluster_summary.sh"
    ```

2. Parse the output to identify:
    - Target Google Cloud `project` (record as `PROJECT_ID` for dashboard
      deployment in Step 5 to avoid drift when `kubectl` and `gcloud` defaults
      differ), cluster operating mode (`clusterMode`: `autopilot`, `standard`,
      or `unknown`), and control plane version (`clusterVersion`). Record
      `clusterMode` as `CLUSTER_MODE` for manifest generation (Step 3) and use
      `clusterVersion` to gate version-dependent features such as `AnyThenFail`
      (GKE `1.36.0-gke.3204000` or later). If `clusterMode` is `unknown`, ask
      the user to confirm whether the cluster runs GKE Autopilot or GKE Standard
      during Step 2 rather than guessing.
    - `sampleZone` and cached Compute Engine catalog paths (`catalogFiles`:
      `machineTypes` and `reservations`, stored outside the repository under
      `/tmp/gke-crossgen-manifests/<cluster-name>/`). Keep raw catalog JSON on
      disk for compact `jq` lookups in Step 3—never dump the entire
      machine-types file into context.
    - Existing node machine families, architectures, and generations (e.g. `e2`,
      `n2`, `c4`).
    - Active container CPU and memory request ratios.
    - Existing StorageClasses and their `volumeBindingMode`.
    - Regional CPU quotas returned by `gcloud compute regions describe`
      (`N2_CPUS`, `C3_CPUS`, `CPUS`, and `PREEMPTIBLE_CPUS`). Note that `C4` and
      `N4` track CPU quotas under Cloud Quotas `CPUS_PER_VM_FAMILY`
      (`vm_family="C4"` or `"N4"`) rather than `C4_CPUS` or `N4_CPUS` in
      `regions describe`, so absence from `regionalQuotas` does not indicate
      zero quota.
    - Active `READY` Compute Engine reservations in the cluster region
      (`reservations`: name, zone, `machineType`, `count`, `inUseCount`,
      `specificReservationRequired`, and resolved `guestCpus`/`memoryGb`).

### Step 2 — Mandatory user interview (STOP AND WAIT)

> [!IMPORTANT]
>
> **MANDATORY TURN BREAKPOINT:** You **must stop calling tools** at this point.
> Do not generate manifests, do not dry-run templates, and do not execute
> further commands until the user answers the interview questions.

Present the cluster assessment findings in clean, human-readable architectural
terms (e.g. cluster version, operating mode—GKE Autopilot vs. GKE Standard—
detected machine families/generations, active StorageClasses, container request
ratios, and any discovered Compute Engine reservations with their exact
`machineType`, `vCPUs`, `memoryGb`, and `specificReservationRequired` flag).

Connect these assessment findings directly to the **Design for Flexibility and
Efficiency (DFE)** framework, explaining how generation-aware ComputeClass and
dynamic late-binding storage safeguard stateful and stateless workloads against
regional stockouts and hardware failures:

1. **Design for Flexibility and Efficiency (DFE) Principles:**
    - High-demand modern machine families (such as `c4` or `n4`) frequently
      experience dynamic regional capacity constraints, stockouts, or quota
      limits during peak demand windows.
    - Pinning workloads to a single machine type or family creates a single
      point of capacity failure, causing pods to stall indefinitely in `Pending`
      state.
    - DFE decouples workload requirements from physical hardware generations by
      defining flexible multi-generation ladders (`c4` -> `n4` -> `n2`) that
      allow GKE Node Auto-Provisioning (NAP) to fall back gracefully to
      available capacity tiers.

2. **Solving Boot Disk Asymmetry Across Generations:**
    - Machine families enforce strict hardware storage contracts. Modern Gen 4
      instances (`c4`, `c4a`, `c4d`, `n4`, `n4a`, `n4d`) require
      `hyperdisk-balanced` boot disks and reject legacy Persistent Disks
      (`pd-*`). Conversely, older generations (`n2`) rely on `pd-balanced` or
      `pd-ssd`.
    - Declaring a uniform `pd-*` boot disk across a multi-generation
      ComputeClass is invalid for Gen 4 hardware and causes provisioning
      failures.
    - Setting `storage.bootDiskType` inside `machineFamily` priority rules
      requires GKE `1.34.1-gke.1431000` or later on both **GKE Standard** and
      **GKE Autopilot**. On **GKE Standard (with NAP)**, the ComputeClass
      explicitly sets asymmetric `storage.bootDiskType` per priority
      (`hyperdisk-balanced` on Gen 4, `pd-balanced` on Gen 2). On **GKE
      Autopilot**, GKE Warden restricts explicit `storage.bootDiskType` to
      `pd-balanced`, so Gen 4 priorities omit `storage.bootDiskType` and let
      Autopilot attach `hyperdisk-balanced`.

3. **Preventing Attachment Deadlocks with Late-Binding Dynamic Storage:**
    - Static or early-binding storage binds persistent volumes in arbitrary
      zones or storage types before the scheduler places the pod.
    - If a PersistentVolume binds to `pd-balanced` in `us-east1-b`, but GKE NAP
      provisions a `c4` node in `us-east1-c`, the pod becomes permanently
      unschedulable due to zone and machine-generation attachment conflicts.
    - Deploying late-binding storage (`volumeBindingMode: WaitForFirstConsumer`)
      defers disk creation until pod placement resolves, ensuring data volumes
      match the provisioned node's zone and generation.

4. **Live Day-2 Performance Tuning with VolumeAttributesClass (VAC):**
    - Stateful workloads experiencing varying traffic patterns do not require
      disruptive pod restarts or data migration to scale performance.
    - For `hyperdisk-balanced` volumes, VolumeAttributesClass enables live,
      non-disruptive modifications of provisioned IOPS and throughput directly
      through the GKE Persistent Disk CSI driver.
    - Compute Engine enforces separate 4-hour cooldowns per disk for IOPS and
      throughput modifications. Changes take up to 15 minutes to take effect
      (during which performance SLAs do not apply), and VAC profiles must fit
      the smallest Gen 4 machine shape in the ComputeClass ladder.

5. **Workload-Aware Rebalancing and Cross-Generation Snapshot Hydration:**
    - Separate stateless and stateful workloads into distinct `ComputeClass`
      resources. Enable `activeMigration.optimizeRulePriority: true` on the
      **stateless** `ComputeClass` for automated promotion when preferred
      capacity recovers.
    - Omit `activeMigration` (or set `optimizeRulePriority: false`) on the
      **stateful** `ComputeClass`. Automated `activeMigration` runs no
      application-level health checks, blocks on restrictive
      `PodDisruptionBudget` rules, and cannot move bound `pd-balanced` PVCs back
      to `c4` because `c4` physically cannot attach `pd-*`.
    - Pair stateful `ComputeClass` resources with a scheduled Day-2 Rebalancer
      CronJob that verifies `PodDisruptionBudget` capacity and workload health
      hooks, skips CSI snapshots on same-storage, same-zone moves (`n4` to `c4`
      on `hyperdisk-balanced`), and uses CSI `VolumeSnapshot` hydration across
      disk families (`pd-balanced` on `n2` to `hyperdisk-balanced` on `c4`/`n4`)
      with zero data loss.

> [!TIP]
>
> **User-Facing Communication Hygiene:**
>
> - Do not mention internal script names (such as `assess_cluster_summary.sh`)
>   or internal agent execution mechanics.
> - Do not present an internal "script implementation plan." The user is an
>   infrastructure operator who cares about cluster findings and architectural
>   trade-offs, not the agent's internal tooling.
> - Reserve implementation plans for **Step 5**, where you present the actual
>   Kubernetes resources (`ComputeClass`, `StorageClass`) to be applied to the
>   cluster.

Ask the user:

1. **Workload statefulness and ComputeClass separation:**
    - Which workload types will use the generated `ComputeClass` manifests?
        - _Option A (Stateful workloads):_ Generates
          `computeclass-stateful.yaml` (default name `general-crossgen-cc`) with
          `activeMigration` omitted or set to `optimizeRulePriority: false` so
          stateful pods do not drain without application health checks.
        - _Option B (Stateless workloads):_ Generates
          `computeclass-stateless.yaml` (default name
          `general-crossgen-stateless-cc`) with
          `activeMigration.optimizeRulePriority: true` for automated promotion.
        - _Option C (Both — recommended for mixed clusters):_ Generates both
          `computeclass-stateful.yaml` and `computeclass-stateless.yaml` to
          separate stateless active migration from stateful workloads. A single
          answer to Questions 2 and 3 applies to both classes by default, or
          provide separate stateful and stateless choices (for example,
          `stateful: Option A, stateless: Option C`). At most one class can use
          `metadata.name: default`.
2. **Workload profile and fallback priority ladder:**
    - What kind of workload do you plan to deploy? If you chose Option C in
      Question 1, provide one shared ladder or separate stateful and stateless
      choices (for example, `stateful: Option A, stateless: Option C`). Spot
      priority rules (`spot: true`) cannot consume Compute Engine reservations.
        - _Option A (General Purpose / Balanced):_ `c4` -> `n4` -> `n2`
        - _Option B (Latency-Critical / Performance):_ Peer compute-optimized
          fixed NUMA shapes `c4` -> `c3`
        - _Option C (Cost-Optimized Batch):_ Spot-to-On-Demand ladder (`n4`
          [spot] -> `c3` [spot] -> `n2` [spot] -> `n2` [on-demand])
        - _Option D (Custom):_ Specify your own machine families or core/memory
          bounds.
3. **Compute Engine reservation and CUD targeting:**
    - Do you have existing committed reservations or reservation pools for the
      priority ladder to target? If you chose Option C in Question 1, provide
      one shared setting or separate stateful and stateless choices (for
      example, `stateful: Option B, stateless: Option D` when stateless uses
      Spot). Cluster Autoscaler caches reservation metadata and can take up to 1
      hour to discover a newly created reservation.
        - _Option A (`Specific` — recommended for
          `specificReservationRequired: true`):_ Targets named reservation pools
          using `reservations.specific` (requires reservation `name`, optional
          `project` and `zones`) and cascades to the next priority rule when
          exhausted.
        - _Option B (`AnyThenFail` — recommended for
          `specificReservationRequired: false`, GKE `1.36.0-gke.3204000+`):_
          Consumes any matching non-specific reservation and cascades directly
          to the next priority rule on exhaustion without on-demand fallback on
          that tier.
        - _Option C (`AnyBestEffort` — GKE Standard default when omitted, not
          recommended for cascading tiers):_ Consumes any matching non-specific
          reservation in the target zone, then falls back to unreserved
          on-demand on that same priority tier rather than cascading. (On GKE
          Autopilot, omitting `reservations` defaults to `NO_RESERVATION` and
          skips reservations unless `reservations.affinity` is explicitly set.)
        - _Option D (`None`):_ Bypasses all reservations and uses on-demand
          only.
4. **Cluster or namespace default status:**
    - Should a generated ComputeClass apply by default to pods lacking a
      `cloud.google.com/compute-class` selector (either cluster-wide through
      `metadata.name: default`, or per-namespace using the
      `cloud.google.com/default-compute-class` namespace label)? If you chose
      Option C in Question 1, name which class (if any) becomes the default (at
      most one can use `metadata.name: default`).
5. **Storage performance requirements (stateful workloads):**
    - Does your stateful workload require dynamic volume performance tuning
      using `VolumeAttributesClass`? Skip or answer `No` if you chose Option B
      (Stateless only) in Question 1.
    - If so, what target parameters are required? (Consult
      [references/design-considerations.md](references/design-considerations.md)
      for the GKE PD CSI driver contract: `iops`, `throughput`, or `type`).
    - Questions 6 through 8 apply cluster-wide (one answer regardless of your
      Question 1 choice).
6. **CMEK encryption:**
    - Do you require a Customer-Managed Encryption Key (Cloud KMS key resource
      ID) for uniform storage encryption?
7. **Cloud Monitoring observability dashboard:**
    - Would you like to generate and deploy a cluster-scoped Cloud Monitoring
      custom dashboard (`monitoring-dashboard.json`) alongside the compute and
      storage manifests? (Requires `roles/monitoring.editor` and
      `monitoring.googleapis.com` enabled.)
8. **Output directory:**
    - Where should generated manifests be saved? (Provide a custom directory
      path, or press Enter to accept default:
      `/tmp/gke-crossgen-manifests/<cluster-name>/`).

**Wait for the user's response before proceeding to Step 3.**

### Step 3 — Generate cluster-specific manifests (Single-Shot Writes)

Once the user provides their choices:

1. Resolve and create the target output directory (`TARGET_OUTPUT_DIR`):
    - Use the user's custom directory if specified.
    - Otherwise, default to: `/tmp/gke-crossgen-manifests/<cluster-name>/`.

    ```bash
    TARGET_OUTPUT_DIR="${USER_OUTPUT_DIR:-/tmp/gke-crossgen-manifests/<cluster-name>}"
    mkdir -p "${TARGET_OUTPUT_DIR}"
    ```

2. **Workload-Scoped Output File Contract:**
    - Write ComputeClass manifests strictly to the workload-scoped target
      filenames selected in Step 2:
        - Stateful ComputeClass:
          `${TARGET_OUTPUT_DIR}/computeclass-stateful.yaml` (default
          `metadata.name: general-crossgen-cc`, omitting `activeMigration` or
          setting `optimizeRulePriority: false`).
        - Stateless ComputeClass:
          `${TARGET_OUTPUT_DIR}/computeclass-stateless.yaml` (default
          `metadata.name: general-crossgen-stateless-cc`, setting
          `activeMigration.optimizeRulePriority: true`).
    - When the user selects Both (Option C), generate both files in
      `${TARGET_OUTPUT_DIR}`. When the user gives separate stateful and
      stateless choices in Questions 2 or 3, synthesize each manifest with its
      own `priorities` and `reservations` rules. When the user gives one shared
      choice, apply the same ladder and reservation affinity to both manifests
      and differ only in `metadata.name` and `activeMigration`.
    - Before writing the selected outputs, remove any stale or unselected
      `computeclass*.yaml` (including legacy `computeclass.yaml`),
      `volumeattributesclass.yaml`, or `monitoring-dashboard.json` files in
      `${TARGET_OUTPUT_DIR}` from prior runs so unselected files are never
      validated or applied later.
    - If invariant checks or dry-run validation detect an error, **overwrite**
      the affected target file directly with `Overwrite: true`.
    - **NEVER** generate ad-hoc secondary, suffixed, or versioned filenames
      (such as `computeclass-standard-gke.yaml` or `computeclass-v2.yaml`). Only
      the selected `computeclass-stateful.yaml` and/or
      `computeclass-stateless.yaml` files may exist in `${TARGET_OUTPUT_DIR}`.

3. **Query Real Machine Catalog Bounds Before Synthesizing YAML:** Never guess
   `minMemoryGb` or assume every `-standard` family provides `4 GiB/vCPU` (for
   example, `c4-standard-4` and `c4d-standard-4` provide `15 GiB`, not `16 GiB`,
   and `c4-standard-2` provides `7 GiB`, not `8 GiB`). Before writing the
   ComputeClass manifest(s) in `${TARGET_OUTPUT_DIR}`, inspect ONLY the
   user-selected families from the cached `${MACHINE_TYPES_JSON}` file (e.g.
   `/tmp/gke-crossgen-manifests/<cluster-name>/machine-types.json`):

    ```bash
    jq -r '.[] | select(.name | test("^(c4|n4|n2)-(highcpu|standard|highmem)-(2|4|8)$")) | [.name, .guestCpus, (.memoryMb / 1024)] | @tsv' \
      "${MACHINE_TYPES_JSON}" | sort
    ```

    Set each priority tier's `minCores` and `minMemoryGb` (or explicit
    `machineType`) directly from those live catalog figures and any discovered
    reservation's exact `guestCpus` and `memoryGb`.

4. **Mandatory Cluster-Mode Boot Disk & CRD Rules:** Follow the official
   [GKE ComputeClass CRD reference](https://docs.cloud.google.com/kubernetes-engine/docs/reference/crds/computeclass)
   and
   [About custom ComputeClasses](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/about-custom-compute-classes)
   strictly. Before emitting any unfamiliar or optional `ComputeClass` field,
   verify its exact path and enum values against the target cluster's installed
   CRD using `kubectl explain computeclass.spec.<field>`. Use
   `spec.nodePoolConfig.imageStreaming.enabled: true` (never top-level
   `spec.imageStreaming`), flat `spec.priorities[].storage.bootDiskType` (never
   nested `storage.bootDisk.diskType`), required `spec.whenUnsatisfiable`
   (`DoNotScaleUp` or `ScaleUpAnyway`, never `ScheduleAnyway`), and
   `reservations.specific` (never `specificReservation`). Never emit
   non-existent `computeclass.kubernetes.io/is-default-class` annotations.

    Apply boot disk settings based on `CLUSTER_MODE`:

    | Machine Family Tier                            | GKE Standard (`CLUSTER_MODE=standard`)                                    | GKE Autopilot (`CLUSTER_MODE=autopilot`)                                                                               | Forbidden in ALL Modes                                                                                                                                |
    | ---------------------------------------------- | ------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
    | `c4`, `c4a`, `c4d`, `n4`, `n4a`, `n4d` (Gen 4) | `storage.bootDiskType: hyperdisk-balanced`                                | **Omit** `storage.bootDiskType` (Autopilot selects `hyperdisk-balanced`; Warden rejects explicit `hyperdisk-balanced`) | **NEVER** set any `pd-*` (`pd-balanced`, `pd-ssd`, `pd-standard`) on Gen 4, even if Autopilot Warden reports `allowed boot disk types: [pd-balanced]` |
    | `c3` (transitional Gen 3)                      | `storage.bootDiskType: hyperdisk-balanced` (recommended) or `pd-balanced` | **Omit** `storage.bootDiskType` (Warden rejects explicit `hyperdisk-balanced`)                                         | Explicit `hyperdisk-balanced` on Autopilot                                                                                                            |
    | `n2`, `n2d`, `c2`, `c2d`, `m2`, `e2` (Gen 2)   | `storage.bootDiskType: pd-balanced`                                       | **Omit** `storage.bootDiskType` or set `pd-balanced`                                                                   | **NEVER** set any `hyperdisk-*`                                                                                                                       |

5. **Write each manifest completely in a single operation** using `write_file`
   directly into `${TARGET_OUTPUT_DIR}`:
    - **DO NOT** copy template files from `assets/` and run `edit_file` on them.
    - Write the full, customized YAML content directly for:
        - `${TARGET_OUTPUT_DIR}/computeclass-stateful.yaml` and/or
          `${TARGET_OUTPUT_DIR}/computeclass-stateless.yaml`: Enforcing the CRD
          schema, catalog-verified `minCores`/`minMemoryGb`, mode-aware boot
          disk contract above, `nodePoolConfig.imageStreaming.enabled: true`,
          reservation affinity, and workload-scoped `activeMigration` (set
          `optimizeRulePriority: false` or omit it for stateful; set
          `optimizeRulePriority: true` for stateless). For example, on GKE
          Standard with NAP for the stateful class (omit `storage.bootDiskType`
          on Gen 4 priorities for GKE Autopilot):

            ```yaml
            # GKE Standard stateful example (on GKE Autopilot, omit
            # storage.bootDiskType on c4 and n4 priorities so Autopilot selects
            # hyperdisk-balanced). Set activeMigration.optimizeRulePriority: true
            # only on computeclass-stateless.yaml.
            # Derive minCores/minMemoryGb from machine-types.json (c4-standard-4
            # provides 15 GiB; n4-standard-4 and n2-standard-4 provide 16 GiB):
            apiVersion: cloud.google.com/v1
            kind: ComputeClass
            metadata:
              name: general-crossgen-cc
            spec:
              nodePoolAutoCreation:
                enabled: true
              activeMigration:
                optimizeRulePriority: false
              nodePoolConfig:
                imageStreaming:
                  enabled: true
              whenUnsatisfiable: DoNotScaleUp
              priorities:
                - machineFamily: c4
                  minCores: 4
                  minMemoryGb: 15
                  reservations:
                    affinity: AnyThenFail # GKE 1.36.0-gke.3204000+ (or Specific / AnyBestEffort)
                  storage:
                    bootDiskType: hyperdisk-balanced
                - machineFamily: n4
                  minCores: 4
                  minMemoryGb: 16
                  storage:
                    bootDiskType: hyperdisk-balanced
                - machineFamily: n2
                  minCores: 4
                  minMemoryGb: 16
                  storage:
                    bootDiskType: pd-balanced
            ```

        - `${TARGET_OUTPUT_DIR}/storageclass-dynamic.yaml`: Enforcing
          `volumeBindingMode: WaitForFirstConsumer` and
          `use-allowed-disk-topology: "true"`.
        - `${TARGET_OUTPUT_DIR}/volumeattributesclass.yaml`: If requested,
          dynamically generate using `apiVersion: storage.k8s.io/v1` and driver
          parameters (`iops`, `throughput`, or `type`) adhering to the GKE PD
          CSI driver contract.
        - `${TARGET_OUTPUT_DIR}/monitoring-dashboard.json`: If requested, read
          `${SKILL_DIR}/assets/monitoring-dashboard.json`, substitute
          `__CLUSTER_NAME__` and `__PROJECT_ID__` with the discovered cluster
          name and `PROJECT_ID` recorded in Step 1, and write the complete JSON
          file in a single `write_file` call (never edit the template in
          `assets/` directly).
6. **Display the generated manifests in the chat response:** Display each
   generated YAML manifest inline inside markdown code blocks so the operator
   can review the exact configurations. If `monitoring-dashboard.json` was
   generated, report its file path and a concise tile summary rather than
   dumping the full JSON payload into chat.

> [!WARNING]
>
> - `TARGET_OUTPUT_DIR` must **never** resolve to a directory inside `projects/`
>   or the repository. If the user specifies an in-repository path, reject it
>   and redirect to `/tmp/gke-crossgen-manifests/<cluster-name>/`.
> - **Never synchronize, copy, or mirror files from `/tmp/` into the project or
>   skill directory.**
> - Never run dry-run commands on the template files in `assets/`. Dry-run
>   validation must only be executed against the newly generated
>   cluster-specific files in `${TARGET_OUTPUT_DIR}`.

### Step 4 — Runtime invariant checklist and server-side dry-run validation

1. Before dry-running, verify the four runtime invariants that Kubernetes
   admission controllers do **not** reject at apply time:
    - **Catalog memory sizing:** Each priority tier's `minCores` and
      `minMemoryGb` match a real shape from `${MACHINE_TYPES_JSON}` without
      near-miss exclusions (for example, `minMemoryGb: 15` for `c4-standard-4`,
      not `16`).
    - **Reservation parity and version gating:** Every tier using
      `reservations.affinity` aligns with discovered reservations in
      `${RESERVATIONS_JSON}` (`Specific` only when
      `specificReservationRequired: true`; `AnyThenFail` or `AnyBestEffort` when
      `specificReservationRequired: false`) and satisfies the reserved
      `machineType`'s `guestCpus` and `memoryGb`. Confirm `clusterVersion` is
      `1.36.0-gke.3204000` or later before emitting `AnyThenFail`, confirm Spot
      priority tiers (`spot: true`) omit `reservations`, and note the 1-hour
      Cluster Autoscaler reservation discovery cache lag for new reservations.
    - **Late-binding storage:** `${TARGET_OUTPUT_DIR}/storageclass-dynamic.yaml`
      (matching `${SKILL_DIR}/assets/storageclass-dynamic.yaml`) sets
      `volumeBindingMode: WaitForFirstConsumer` and
      `parameters.use-allowed-disk-topology: "true"`.
    - **Workload-scoped `activeMigration`:** Confirm
      `computeclass-stateful.yaml` omits `activeMigration` or sets
      `optimizeRulePriority: false`, and confirm `computeclass-stateless.yaml`
      sets `optimizeRulePriority: true`.

2. Execute server-side dry-run validation directly against the target GKE
   cluster to verify CRD schemas, GKE Warden rules, and admission webhooks:

    ```bash
    kubectl apply --server-side --dry-run=server -f "${TARGET_OUTPUT_DIR}/storageclass-dynamic.yaml"
    if [ -f "${TARGET_OUTPUT_DIR}/volumeattributesclass.yaml" ]; then
      kubectl apply --server-side --dry-run=server -f "${TARGET_OUTPUT_DIR}/volumeattributesclass.yaml"
    fi
    validated_cc=0
    for cc_file in \
      "${TARGET_OUTPUT_DIR}/computeclass-stateful.yaml" \
      "${TARGET_OUTPUT_DIR}/computeclass-stateless.yaml"; do
      if [ -f "${cc_file}" ]; then
        kubectl apply --server-side --dry-run=server -f "${cc_file}"
        validated_cc=$((validated_cc + 1))
      fi
    done
    if [ "${validated_cc}" -eq 0 ]; then
      echo "Error: no ComputeClass manifest found in ${TARGET_OUTPUT_DIR}" >&2
      exit 1
    fi
    if [ -f "${TARGET_OUTPUT_DIR}/monitoring-dashboard.json" ]; then
      jq empty "${TARGET_OUTPUT_DIR}/monitoring-dashboard.json"
      ! grep -Eq '__CLUSTER_NAME__|__PROJECT_ID__' "${TARGET_OUTPUT_DIR}/monitoring-dashboard.json"
    fi
    ```

    If admission webhooks return errors, resolve them by overwriting the target
    file in `${TARGET_OUTPUT_DIR}` and re-running server-side dry-run validation
    against that exact modified file before proceeding to Step 5. Never assign
    `pd-*` boot disks to Gen 4 priorities.

### Step 5 — Deployment and validation offer

1. With user approval, apply only the explicit validated Kubernetes manifests
   (and deploy the Cloud Monitoring dashboard if generated, using the
   `PROJECT_ID` recorded in Step 1):

    ```bash
    PROJECT_ID="<PROJECT_ID>"
    kubectl apply -f "${TARGET_OUTPUT_DIR}/storageclass-dynamic.yaml"
    if [ -f "${TARGET_OUTPUT_DIR}/volumeattributesclass.yaml" ]; then
      kubectl apply -f "${TARGET_OUTPUT_DIR}/volumeattributesclass.yaml"
    fi
    for cc_file in \
      "${TARGET_OUTPUT_DIR}/computeclass-stateful.yaml" \
      "${TARGET_OUTPUT_DIR}/computeclass-stateless.yaml"; do
      if [ -f "${cc_file}" ]; then
        kubectl apply -f "${cc_file}"
      fi
    done
    if [ -f "${TARGET_OUTPUT_DIR}/monitoring-dashboard.json" ]; then
      if DASHBOARD_NAME=$(gcloud monitoring dashboards create \
        --config-from-file="${TARGET_OUTPUT_DIR}/monitoring-dashboard.json" \
        --project="${PROJECT_ID}" \
        --format="value(name)") && [ -n "${DASHBOARD_NAME}" ]; then
        echo "Dashboard URL: https://console.cloud.google.com/monitoring/dashboards/builder/${DASHBOARD_NAME##*/}?project=${PROJECT_ID}"
        echo "Cleanup command: gcloud monitoring dashboards delete ${DASHBOARD_NAME} --project=${PROJECT_ID} --quiet"
      else
        echo "Warning: dashboard creation failed. Verify monitoring.googleapis.com is enabled and you have roles/monitoring.editor." >&2
      fi
    fi
    ```

2. Confirm successful deployment and resource health:

    ```bash
    kubectl get computeclass,storageclass,volumeattributesclass
    ```

3. **Ask the user if they would like a guided validation demo:** Present the
   deployment confirmation to the user and ask:
    > _"The generation-aware ComputeClass, StorageClass, and
    > VolumeAttributesClass are now active on your cluster. Would you like me to
    > guide you through a live validation demo using a sample stateful
    > application to test node autoscaling, live IOPS tuning, stockout fallback,
    > and rebalancing?"_
4. **Follow-up based on user choice:**
    - **If the user answers YES:** Refer to the project `README.md` walkthrough
      and guide them through the validation stages:
        1. Deploying the sample workload (`demo/kafka-cluster.yaml`) with
           `dynamic-sc` and verifying preferred Gen 4 (`c4`/`n4`) node
           provisioning and late-binding Hyperdisk storage.
        2. Testing dynamic live IOPS tuning by attaching `VolumeAttributesClass`
           (`hyperdisk-performance-vac`) to the bound PVC.
        3. Simulating a regional capacity stockout by scaling the StatefulSet
           replicas and verifying fallback to `n2` nodes with `pd-balanced` boot
           disks without mount deadlocks.
        4. Verifying cross-generation storage migration using the Day-2
           rebalancer `CronJob` (`demo/rebalancer-cronjob.yaml` and
           `demo/rebalance_capacity_watcher.sh`).
    - **If the user answers NO (or already has existing workloads):** Provide
      concise guidance on how their existing workloads can consume the newly
      deployed resources:
        - Target the ComputeClass using
          `nodeSelector: cloud.google.com/compute-class: <name>` (or note that
          it applies by default if named `default` or bound to a namespace using
          the `cloud.google.com/default-compute-class` label).
        - Reference `storageClassName: dynamic-sc` and
          `volumeAttributesClassName: <name>` on PVCs.
        - Note that the project `README.md` walkthrough is available whenever
          they want to test fallback behavior offline.
