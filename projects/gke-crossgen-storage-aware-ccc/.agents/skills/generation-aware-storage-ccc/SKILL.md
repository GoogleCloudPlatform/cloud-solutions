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
`VolumeAttributesClass` resources to prevent node stockouts, supply admission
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
- Path to directory for generated GKE manifests (configurable via user prompt;
  defaults to `/tmp/gke-crossgen-manifests/<cluster-name>/`).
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
  asymmetry, SAN SPOF, live catalog sizing, reservation parity, and CMEK.
- `references/observability-queries.md`: Cloud Monitoring and PromQL queries for
  CSI latency and NAP tracking.
- Project `README.md`: Deployment guide for simulating regional stockouts,
  demonstrating live IOPS tuning, and verifying fallback with the Kafka testbed
  workload (`demo/kafka-cluster.yaml`).
- Official GKE documentation:
  [About custom ComputeClasses](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/about-custom-compute-classes)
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
    - Cluster operating mode (`clusterMode`: `autopilot`, `standard`, or
      `unknown`). Record this value as `CLUSTER_MODE` for manifest generation
      (Step 3). If `clusterMode` is `unknown`, ask the user to confirm whether
      the cluster runs GKE Autopilot or GKE Standard during Step 2 rather than
      guessing.
    - `sampleZone` and cached Compute Engine catalog paths (`catalogFiles`:
      `machineTypes` and `reservations`, stored outside the repository under
      `/tmp/gke-crossgen-manifests/<cluster-name>/`). Keep raw catalog JSON on
      disk for compact `jq` lookups in Step 3—never dump the entire
      machine-types file into context.
    - Existing node machine families, architectures, and generations (e.g. `e2`,
      `n2`, `c4`).
    - Active container CPU and memory request ratios.
    - Existing StorageClasses and their `volumeBindingMode`.
    - Regional CPU quotas (`C4_CPUS`, `N4_CPUS`, `N2_CPUS`) to detect regional
      capacity constraints or missing quotas upfront.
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
    - On **GKE Standard (with NAP)**, the ComputeClass explicitly sets
      asymmetric `storage.bootDiskType` per priority (`hyperdisk-balanced` on
      Gen 4, `pd-balanced` on Gen 2). On **GKE Autopilot**, GKE Warden restricts
      explicit `storage.bootDiskType` to `pd-balanced`, so Gen 4 priorities omit
      `storage.bootDiskType` and let Autopilot attach `hyperdisk-balanced`
      automatically.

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

5. **Resolving Storage Gravity via Universal Snapshot Hydration:**
    - When primary capacity recovers, GKE active migration
      (`optimizeRulePriority: true`) cannot move stateful pods bound to
      `pd-balanced` back to `c4` because `c4` physically cannot attach `pd-*`.
    - Universal snapshot hydration leverages Google Cloud's unified block
      storage snapshot format: taking a CSI `VolumeSnapshot` of a `pd-balanced`
      volume on `n2` and restoring it into a `hyperdisk-balanced` volume on `c4`
      allows stateful workloads to cut over with zero data loss.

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

1. **Workload profile & fallback priority ladder:**
    - What kind of workload do you plan to deploy?
        - _Option A (General Purpose / Balanced):_ `c4` -> `n4` -> `n2`
        - _Option B (Latency-Critical / Performance):_ Peer compute-optimized
          fixed NUMA shapes `c4` -> `c3`
        - _Option C (Cost-Optimized Batch):_ Spot-to-On-Demand ladder (`n4`
          [spot] -> `c3` [spot] -> `n2` [spot] -> `n2` [on-demand])
        - _Option D (Custom):_ Specify your own machine families or core/memory
          bounds.
2. **Compute Engine Reservation & CUD targeting:**
    - Do you have existing committed reservations or reservation pools you
      want this ComputeClass priority ladder to target?
        - _Option A (Default - `AnyBestEffort`):_ Consumes any matching shared
          reservation in the target zone before on-demand.
        - _Option B (`Specific`):_ Explicitly targets named reservation pools
          via `reservations.specific` (requires reservation `name`, optional
          `project` and `zones`).
        - _Option C (`AnyThenFail`):_ Consumes any matching non-specific
          reservation without falling back to on-demand.
        - _Option D (`None`):_ Bypasses all reservations and strictly uses
          on-demand.
3. **Cluster or namespace default status:**
    - Should this ComputeClass apply by default to pods lacking a
      `cloud.google.com/compute-class` selector (either cluster-wide via
      `metadata.name: default`, or per-namespace via the
      `cloud.google.com/default-compute-class` namespace label)?
4. **Storage performance requirements:**
    - Does your stateful workload require dynamic volume performance tuning via
      `VolumeAttributesClass`?
    - If so, what target parameters are required? (Consult
      [references/design-considerations.md](references/design-considerations.md)
      for the GKE PD CSI driver contract: `iops`, `throughput`, or `type`).
5. **CMEK encryption:**
    - Do you require a Customer-Managed Encryption Key (Cloud KMS key resource
      ID) for uniform storage encryption?
6. **Output directory:**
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

2. **Single Canonical Output File Contract:**
    - The ComputeClass manifest MUST be written to the exact canonical file:
      `${TARGET_OUTPUT_DIR}/computeclass.yaml`.
    - If invariant checks or dry-run validation detect an error, **overwrite**
      `${TARGET_OUTPUT_DIR}/computeclass.yaml` directly with `Overwrite: true`.
    - **NEVER** generate secondary, suffixed, or alternative filenames (such as
      `computeclass-standard-gke.yaml` or `computeclass-v2.yaml`). Exactly one
      ComputeClass file must exist in `${TARGET_OUTPUT_DIR}`.

3. **Query Real Machine Catalog Bounds Before Synthesizing YAML:**
   Never guess `minMemoryGb` or assume every `-standard` family provides
   `4 GiB/vCPU` (for example, `c4-standard-4` and `c4d-standard-4` provide
   `15 GiB`, not `16 GiB`, and `c4-standard-2` provides `7 GiB`, not `8 GiB`).
   Before writing `${TARGET_OUTPUT_DIR}/computeclass.yaml`, inspect ONLY the
   user-selected families from the cached `${MACHINE_TYPES_JSON}` file (e.g.
   `/tmp/gke-crossgen-manifests/<cluster-name>/machine-types.json`):

   ```bash
   jq -r '.[] | select(.name | test("^(c4|n4|n2)-(highcpu|standard|highmem)-(2|4|8)$")) | [.name, .guestCpus, (.memoryMb / 1024)] | @tsv' \
     "${MACHINE_TYPES_JSON}" | sort
   ```

   Set each priority tier's `minCores` and `minMemoryGb` (or explicit
   `machineType`) directly from those live catalog figures and any discovered
   reservation's exact `guestCpus` and `memoryGb`.

4. **Mandatory Cluster-Mode Boot Disk & CRD Rules:**
   Follow the official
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

   | Machine Family Tier | GKE Standard (`CLUSTER_MODE=standard`) | GKE Autopilot (`CLUSTER_MODE=autopilot`) | Forbidden in ALL Modes |
   | --- | --- | --- | --- |
   | `c4`, `c4a`, `c4d`, `n4`, `n4a`, `n4d` (Gen 4) | `storage.bootDiskType: hyperdisk-balanced` | **Omit** `storage.bootDiskType` (Autopilot selects `hyperdisk-balanced`; Warden rejects explicit `hyperdisk-balanced`) | **NEVER** set any `pd-*` (`pd-balanced`, `pd-ssd`, `pd-standard`) on Gen 4, even if Autopilot Warden reports `allowed boot disk types: [pd-balanced]` |
   | `c3` (transitional Gen 3) | `storage.bootDiskType: hyperdisk-balanced` (recommended) or `pd-balanced` | **Omit** `storage.bootDiskType` (Warden rejects explicit `hyperdisk-balanced`) | Explicit `hyperdisk-balanced` on Autopilot |
   | `n2`, `n2d`, `c2`, `c2d`, `m2`, `e2` (Gen 2) | `storage.bootDiskType: pd-balanced` | **Omit** `storage.bootDiskType` or set `pd-balanced` | **NEVER** set any `hyperdisk-*` |

5. **Write each manifest completely in a single operation** using `write_file`
   directly into `${TARGET_OUTPUT_DIR}`:
    - **DO NOT** copy template files from `assets/` and run `edit_file` on them.
    - Write the full, customized YAML content directly for:
        - `${TARGET_OUTPUT_DIR}/computeclass.yaml`: Enforcing the CRD schema,
          catalog-verified `minCores`/`minMemoryGb`, mode-aware boot disk
          contract above, `activeMigration.optimizeRulePriority: true`,
          `nodePoolConfig.imageStreaming.enabled: true`, and reservation
          affinity (for example, on GKE Standard with NAP; omit
          `storage.bootDiskType` on Gen 4 priorities for GKE Autopilot):

          ```yaml
          # GKE Standard example (on GKE Autopilot, omit storage.bootDiskType
          # on c4 and n4 priorities so Autopilot selects hyperdisk-balanced).
          # Derive minCores/minMemoryGb from machine-types.json (c4-standard-4
          # provides 15 GiB; n4-standard-4 and n2-standard-4 provide 16 GiB):
          spec:
            nodePoolAutoCreation:
              enabled: true
            activeMigration:
              optimizeRulePriority: true
            nodePoolConfig:
              imageStreaming:
                enabled: true
            whenUnsatisfiable: DoNotScaleUp
            priorities:
              - machineFamily: c4
                minCores: 4
                minMemoryGb: 15
                reservations:
                  affinity: AnyBestEffort # or AnyThenFail / Specific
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
6. **Display the generated YAML manifests in the chat response** inside markdown
   code blocks so the operator can review the exact configurations.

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

1. Before dry-running, verify the three runtime invariants that Kubernetes
   admission controllers do **not** reject at apply time:
    - **Catalog memory sizing:** Each priority tier's `minCores` and
      `minMemoryGb` match a real shape from `${MACHINE_TYPES_JSON}` without
      near-miss exclusions (for example, `minMemoryGb: 15` for `c4-standard-4`,
      not `16`).
    - **Reservation parity:** Every tier using `reservations.affinity` aligns
      with discovered reservations in `${RESERVATIONS_JSON}` (`Specific` only
      when `specificReservationRequired: true`; `AnyThenFail` or `AnyBestEffort`
      when `specificReservationRequired: false`) and satisfies the reserved
      `machineType`'s `guestCpus` and `memoryGb`.
    - **Late-binding storage:** `${TARGET_OUTPUT_DIR}/storageclass-dynamic.yaml`
      (matching `${SKILL_DIR}/assets/storageclass-dynamic.yaml`) sets
      `volumeBindingMode: WaitForFirstConsumer` and
      `parameters.use-allowed-disk-topology: "true"`.

2. Execute server-side dry-run validation directly against the target GKE
   cluster to verify CRD schemas, GKE Warden rules, and admission webhooks:

    ```bash
    kubectl apply --server-side --dry-run=server -f "${TARGET_OUTPUT_DIR}/storageclass-dynamic.yaml"
    if [ -f "${TARGET_OUTPUT_DIR}/volumeattributesclass.yaml" ]; then
      kubectl apply --server-side --dry-run=server -f "${TARGET_OUTPUT_DIR}/volumeattributesclass.yaml"
    fi
    kubectl apply --server-side --dry-run=server -f "${TARGET_OUTPUT_DIR}/computeclass.yaml"
    ```

    If admission webhooks return errors, resolve them by overwriting the
    canonical file in `${TARGET_OUTPUT_DIR}` and re-running server-side dry-run
    validation against that exact modified file before proceeding to Step 5.
    Never assign `pd-*` boot disks to Gen 4 priorities.

### Step 5 — Deployment and validation offer

1. With user approval, apply the validated manifests:

    ```bash
    kubectl apply -f "${TARGET_OUTPUT_DIR}/"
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
        1. Deploying the sample workload (`demo/kafka-cluster.yaml`)
           with `dynamic-sc` and verifying preferred Gen 4 (`c4`/`n4`) node
           provisioning and late-binding Hyperdisk storage.
        2. Testing dynamic live IOPS tuning by attaching `VolumeAttributesClass`
           (`hyperdisk-performance-vac`) to the bound PVC.
        3. Simulating a regional capacity stockout by scaling the StatefulSet
           replicas and verifying fallback to `n2` nodes with `pd-balanced` boot
           disks without mount deadlocks.
        4. Verifying cross-generation storage migration via CSI VolumeSnapshot
           rebalancing using `demo/rebalance_capacity_watcher.sh`.
    - **If the user answers NO (or already has existing workloads):** Provide
      concise guidance on how their existing workloads can consume the newly
      deployed resources:
        - Target the ComputeClass via
          `nodeSelector: cloud.google.com/compute-class: <name>` (or note that
          it applies by default if named `default` or bound to a namespace via
          the `cloud.google.com/default-compute-class` label).
        - Reference `storageClassName: dynamic-sc` and
          `volumeAttributesClassName: <name>` on PVCs.
        - Note that the project `README.md` walkthrough is available whenever
          they want to test fallback behavior offline.
