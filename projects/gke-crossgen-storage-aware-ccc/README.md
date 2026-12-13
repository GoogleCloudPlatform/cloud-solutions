# Generation-aware storage provisioning for GKE ComputeClass

Fourth-generation (Gen4) Compute Engine machine series, such as `c4` and `n4`,
require Google Cloud Hyperdisk storage volumes such as `hyperdisk-balanced` and
cannot attach legacy Persistent Disks. In contrast, second-generation (Gen2)
machine series, such as `n2` and `c2`, default to Persistent Disk such as
`pd-balanced`, and Google Kubernetes Engine (GKE) Autopilot admission webhooks
reject Hyperdisk boot disks on Gen2 nodes. When a cluster falls back across
hardware generations during regional capacity stockouts, stateful workloads
stall in `ContainerCreating` unless compute selection and storage provisioning
coordinate across generations.

This project provides a reference architecture, a Terraform testbed, an
[Agent Skill](https://agentskills.io/home) for generating and validating
generation-aware GKE manifests, and a replicated Apache Kafka demo workload with
live performance tuning and Day-2 cross-generation storage rebalancing.

## Architecture

The solution coordinates compute priority ladders, late-binding dynamic storage,
declarative volume tuning, and Container Storage Interface (CSI) snapshot
rebalancing across GKE Autopilot and GKE Standard clusters with Node
Auto-Provisioning (NAP) enabled.

```mermaid
flowchart TB
    subgraph AgentSkill ["Agent Skill (.agents/skills/generation-aware-storage-ccc)"]
        Discovery["Cluster and Compute Engine catalog discovery"]
        Validator["Catalog sizing check, server dry-run, Monitoring dashboard"]
    end

    subgraph ControlPlane ["GKE scheduling and storage policy"]
        CCC["Stateful ComputeClass (optimizeRulePriority: false)"]
        CCCStateless["Stateless ComputeClass (optimizeRulePriority: true, optional)"]
        SC["Dynamic StorageClass (WaitForFirstConsumer + topology)"]
        VAC["VolumeAttributesClass (live Hyperdisk IOPS and throughput)"]
    end

    subgraph PrimaryTier ["Preferred Gen4 tier (reserved C4 capacity)"]
        C4Node["c4-standard-4 node (hyperdisk-balanced boot disk)"]
        Broker0["kafka-cluster-0"]
        HD0["hyperdisk-balanced PVC (tuned to 6000 IOPS)"]
    end

    subgraph FallbackTier ["Fallback Gen2 tier (on-demand N2 during stockout)"]
        N2Node["n2-standard-4 node (pd-balanced boot disk)"]
        Broker1["kafka-cluster-1"]
        PD1["pd-balanced PVC"]
    end

    subgraph Day2 ["Day-2 capacity recovery (PDB + health-gated CronJob)"]
        CronJob["rebalancer-cronjob.yaml + rebalance_capacity_watcher.sh"]
        Reattach["Same-disk fast path (quiesce and reattach in same zone)"]
        Snap["CSI VolumeSnapshot -> new hyperdisk-balanced PVC on C4"]
    end

    Discovery --> Validator
    Validator --> CCC
    Validator --> CCCStateless
    Validator --> SC
    Validator --> VAC

    CCC --> C4Node
    CCC --> N2Node
    SC --> HD0
    SC --> PD1
    VAC --> HD0

    Broker0 --> C4Node
    Broker0 --> HD0
    Broker1 --> N2Node
    Broker1 --> PD1

    PD1 --> CronJob
    CronJob --> Reattach
    CronJob --> Snap
    Snap --> C4Node
```

### Components

- **Terraform testbed (`terraform/`)**: Provisions an isolated Virtual Private
  Cloud (VPC) network and subnetwork with Private Google Access enabled, a Cloud
  Router and Cloud Network Address Translation (NAT) gateway for private-node
  outbound egress, a GKE Autopilot cluster with private nodes in the `REGULAR`
  release channel, a single-instance `c4-standard-4` Compute Engine
  reservation (`specific_reservation_required = false`) to trigger a
  deterministic capacity stockout when scaling beyond one broker, and a Direct
  Workload Identity Federation IAM binding (`roles/compute.viewer`) for the
  `crossgen-stateful-rebalancer` Kubernetes `ServiceAccount`.
- **Agent Skill (`.agents/skills/generation-aware-storage-ccc/`)**: Discovers
  the active GKE cluster operating mode and live Compute Engine machine-type and
  reservation catalogs, interviews you for workload requirements, synthesizes
  workload-scoped stateful (`general-crossgen-cc`,
  `optimizeRulePriority: false`) and stateless
  (`general-crossgen-stateless-cc`, `optimizeRulePriority: true`) `ComputeClass`
  manifests, late-binding `StorageClass`, `VolumeAttributesClass` (VAC), and an
  optional Cloud Monitoring dashboard, verifies catalog sizing and reservation
  parity, runs server-side dry-runs, and applies the manifests after approval.
- **Stateful demo workload and Day-2 automation (`demo/`)**: Includes a
  replicated Apache Kafka KRaft `StatefulSet` (`kafka-cluster.yaml`) with the
  `rebalance.gke.io/enabled: "true"` opt-in annotation and a `policy/v1`
  `PodDisruptionBudget` (`kafka-cluster-pdb`), an In-Sync Replicas (ISR) and
  sequence-gap verification helper (`kafka_data_continuity.sh`), a least-privilege
  Day-2 `CronJob` (`rebalancer-cronjob.yaml`), and `rebalance_capacity_watcher.sh`
  to walk higher-priority tiers (`0 .. k-1`), enforce `PodDisruptionBudget` and
  health gates, and promote stranded Gen2 brokers back to Gen4 Hyperdisk volumes
  when C4 capacity returns.

## Requirements

To deploy the testbed, run the Agent Skill, and execute the Kafka walkthrough,
you need:

- A Google Cloud project with billing enabled and regional virtual CPU (vCPU)
  quota for `C4`, `N4`, and `N2` machine families in a target region that
  supports all three families, such as `us-central1`.
- An account granted the following Identity and Access Management (IAM) roles on
  the project:
    - Service Usage Admin (`roles/serviceusage.serviceUsageAdmin`)
    - Kubernetes Engine Admin (`roles/container.admin`)
    - Compute Network Admin (`roles/compute.networkAdmin`)
    - Compute Instance Admin (v1) (`roles/compute.instanceAdmin.v1`)
    - Compute Storage Admin (`roles/compute.storageAdmin`)
    - Service Account User (`roles/iam.serviceAccountUser`)
    - Project IAM Admin (`roles/resourcemanager.projectIamAdmin`) or Security
      Admin (`roles/iam.securityAdmin`) to bind `roles/compute.viewer` to the
      rebalancer Workload Identity Federation principal (omit by passing
      `-var="enable_rebalancer_wif=false"` to `terraform apply`)
    - Monitoring Editor (`roles/monitoring.editor`) _(optional)_ to deploy the
      Cloud Monitoring dashboard generated by the Agent Skill (requires
      `monitoring.googleapis.com` enabled)
- The
  [Google Cloud command-line interface (CLI)](https://cloud.google.com/sdk/docs/install)
  (`gcloud` 480.0.0 or later), `kubectl` (1.30 or later),
  [GKE `kubectl` auth plugin](https://docs.cloud.google.com/kubernetes-engine/docs/how-to/cluster-access-for-kubectl#install_plugin)
  (`gke-gcloud-auth-plugin`), `jq`, and
  [Terraform](https://developer.hashicorp.com/terraform/install) installed.
- An AI coding agent CLI that supports the
  [Agent Skills](https://agentskills.io/home) specification, such as
  [Gemini CLI](https://geminicli.com/docs/cli/skills/) or
  [Antigravity CLI](https://antigravity.google/docs/skills).

## Prepare the environment

1.  Set your project and region environment variables and authenticate the
    `gcloud` CLI:

    ```bash
    export PROJECT_ID="YOUR_PROJECT_ID"
    export REGION="us-central1"
    gcloud config set project "${PROJECT_ID}"
    gcloud auth login
    gcloud auth application-default login
    ```

1.  Clone the repository using sparse checkout and change to the project
    directory:

    ```bash
    git clone --filter=blob:none --no-checkout https://github.com/GoogleCloudPlatform/cloud-solutions
    cd cloud-solutions
    git sparse-checkout set --cone projects/gke-crossgen-storage-aware-ccc
    git checkout
    cd projects/gke-crossgen-storage-aware-ccc
    ```

## Deploy the testbed with Terraform

If you already have a GKE cluster and want to generate manifests for it, skip to
[Generate, validate, and apply manifests with the Agent Skill](#generate-validate-and-apply-manifests-with-the-agent-skill).

To provision the GKE Autopilot cluster and single-instance `c4-standard-4`
reservation:

1.  Initialize and apply the Terraform configuration from the project root. By
    default, Terraform places the C4 reservation in the first `UP` zone of
    `${REGION}` (pass `-var="reservation_zone=<ZONE>"` to select another zone in
    the same region):

    ```bash
    terraform -chdir=terraform init
    terraform -chdir=terraform apply \
      -var="project_id=${PROJECT_ID}" \
      -var="region=${REGION}"
    ```

1.  Capture the provisioned cluster name, reservation name, reservation zone,
    and Workload Identity Federation principal, authenticate `kubectl`, and
    verify that the cluster is clean and the C4 reservation shows
    `IN_USE_COUNT=0` out of `COUNT=1`:

    ```bash
    export CLUSTER_NAME=$(terraform -chdir=terraform output -raw cluster_name)
    export RES_NAME=$(terraform -chdir=terraform output -raw c4_reservation_name)
    export ZONE=$(terraform -chdir=terraform output -raw reservation_zone)
    terraform -chdir=terraform output -raw rebalancer_wif_principal
    gcloud container clusters get-credentials "${CLUSTER_NAME}" \
      --region="${REGION}" \
      --project="${PROJECT_ID}"
    kubectl config current-context
    gcloud compute reservations list \
      --project="${PROJECT_ID}" \
      --filter="name=${RES_NAME}"
    ```

    > [!NOTE]
    >
    > Provision the Terraform testbed at least 1 hour before a live demo or
    > stockout test. GKE Cluster Autoscaler caches Compute Engine reservation
    > metadata and can take up to 1 hour to discover a newly created
    > reservation. Resizing an already-discovered reservation is typically
    > recognized sooner, though if `kafka-cluster-1` stays `Pending` during
    > rebalancing, wait for the next cache refresh.

## Generate, validate, and apply manifests with the Agent Skill

Start your agent CLI from the `projects/gke-crossgen-storage-aware-ccc`
directory so it discovers the `generation-aware-storage-ccc` skill under
`.agents/skills/`. The skill writes generated manifests outside the repository
under `/tmp/gke-crossgen-manifests/${CLUSTER_NAME}/`.

1.  Trigger read-only cluster discovery and the design interview:

    ```text
    Help design GKE infrastructure for my workloads with flexibility,
    efficiency, and capacity stockouts in mind.
    ```

    Verify that the skill detects `clusterMode: autopilot`, `clusterVersion`,
    `project`, and `sampleZone: us-central1-a`, caches Compute Engine
    `machine-types.json` and `reservations.json` under
    `/tmp/gke-crossgen-manifests/<cluster-name>/`, and surfaces the
    `c4-standard-4` reservation (4 vCPU, 15 GiB,
    `specificReservationRequired: false`).

1.  Provide your answers to the Step 2 design interview:

    ```text
    1. Workload statefulness: Option A (Stateful workloads ->
       `computeclass-stateful.yaml`, named `general-crossgen-cc` with
       `activeMigration.optimizeRulePriority: false`).
    2. Workload profile and fallback ladder: Option A (General Purpose /
       Balanced: c4 -> n4 -> n2), targeting 4-vCPU standard-tier nodes.
    3. Reservations: Option B (`AnyThenFail`) on the Gen4 priorities (`c4` and
       `n4`) only, leaving the Gen2 (`n2`) fallback priority on-demand (no
       reservation affinity) so it can scale up when the C4 reservation is
       exhausted.
    4. Default status: No, do not set it as cluster or namespace default.
    5. Storage performance (VolumeAttributesClass): Yes, create
       `hyperdisk-performance-vac` with `iops: "6000"` and `throughput: "240Mi"`,
       alongside `dynamic-sc`.
    6. CMEK encryption: No.
    7. Cloud Monitoring dashboard: Yes (or No to skip).
    8. Output directory: Accept the default
       (`/tmp/gke-crossgen-manifests/<cluster-name>/`).
    ```

    Verify that the skill queries `machine-types.json`, sets `minMemoryGb: 15`
    on `c4` and `16` on `n4` and `n2`, omits `storage.bootDiskType` on Gen4
    priorities for GKE Autopilot admission compliance, keeps
    `activeMigration.optimizeRulePriority: false` in
    `computeclass-stateful.yaml`, confirms resolved shapes (`c4-standard-4`,
    `n4-standard-4`, and `n2-standard-4`) and reservation parity against the
    live catalog, and passes server-side dry-run on all generated manifests
    (plus JSON validation on `monitoring-dashboard.json` if selected).

1.  Approve deployment of the validated manifests:

    ```text
    Approved. Apply the validated manifests to the cluster. Skip the interactive
    walkthrough.
    ```

1.  Confirm that the cluster resources are active (and open the printed Cloud
    Monitoring dashboard URL if you selected Question 7):

    ```bash
    kubectl get computeclass general-crossgen-cc
    kubectl get sc dynamic-sc
    kubectl get volumeattributesclass hyperdisk-performance-vac
    ```

## Run the Kafka failover, live IOPS tuning, and Day-2 rebalance walkthrough

Run all commands in this section from the `demo/` directory:

```bash
cd demo
```

### Deploy Kafka on Gen4 compute and Hyperdisk

1.  Apply the single-replica Kafka KRaft `StatefulSet` and wait until
    `kafka-cluster-0` reaches `1/1 Running`:

    ```bash
    kubectl apply -f kafka-cluster.yaml
    kubectl get pods -l app=kafka -o wide -w
    ```

1.  Stop the watch (`Ctrl+C`) and inspect the provisioned node, data disk, and
    reservation utilization:

    ```bash
    kubectl get nodes \
      -L node.kubernetes.io/instance-type,cloud.google.com/machine-family,cloud.google.com/gke-boot-disk,topology.kubernetes.io/zone
    PV0=$(kubectl get pvc kafka-data-kafka-cluster-0 -o jsonpath='{.spec.volumeName}')
    gcloud compute disks describe "${PV0}" \
      --zone="${ZONE}" \
      --project="${PROJECT_ID}" \
      --format="table(name,type.basename(),sizeGb,provisionedIops,provisionedThroughput)"
    gcloud compute reservations list \
      --project="${PROJECT_ID}" \
      --filter="name=${RES_NAME}"
    ```

    Confirm that `kafka-cluster-0` runs on `c4-standard-4` with a
    `hyperdisk-balanced` boot disk, `PV0` is a 50 GiB `hyperdisk-balanced` data
    disk, and the C4 reservation reports `IN_USE_COUNT=1` out of `COUNT=1`.

### Tune Hyperdisk IOPS without pod restarts

1.  Patch `kafka-data-kafka-cluster-0` to bind `hyperdisk-performance-vac`:

    ```bash
    kubectl patch pvc kafka-data-kafka-cluster-0 \
      -p '{"spec":{"volumeAttributesClassName":"hyperdisk-performance-vac"}}'
    ```

1.  Wait approximately 15 to 30 seconds and verify that Input/Output Operations
    Per Second (IOPS) and throughput update in place with zero pod restarts:

    ```bash
    kubectl get pvc kafka-data-kafka-cluster-0 \
      -o jsonpath='{.spec.volumeAttributesClassName} -> {.status.currentVolumeAttributesClassName}{"\n"}'
    kubectl get pod kafka-cluster-0 \
      -o jsonpath='restarts={.status.containerStatuses[0].restartCount}{"\n"}'
    PV0=$(kubectl get pvc kafka-data-kafka-cluster-0 -o jsonpath='{.spec.volumeName}')
    gcloud compute disks describe "${PV0}" \
      --zone="${ZONE}" \
      --project="${PROJECT_ID}" \
      --format="table(name,type.basename(),sizeGb,provisionedIops,provisionedThroughput)"
    ```

    Confirm `hyperdisk-performance-vac -> hyperdisk-performance-vac` and
    `restarts=0`. Compute Engine propagates the underlying `disks.update`
    operation asynchronously over 5 to 15 minutes, so you can continue directly
    into the stockout step and re-check `gcloud compute disks describe` during
    final verification to observe `provisionedIops=6000` and
    `provisionedThroughput=240`.

### Simulate a C4 stockout and verify fallback to N2

1.  Scale the Kafka `StatefulSet` to 2 replicas and watch `kafka-cluster-1`
    schedule. Because `kafka-cluster-0` consumes the only C4 reservation slot
    and Gen4 tiers enforce `reservations.affinity: AnyThenFail`, GKE falls back
    to the on-demand Gen2 `n2` tier:

    ```bash
    kubectl scale statefulset kafka-cluster --replicas=2
    kubectl get pods -l app=kafka -o wide -w
    ```

1.  Once `kafka-cluster-1` is `1/1 Running`, stop the watch (`Ctrl+C`), inspect
    the new node and PersistentVolume (PV), and seed a replicated topic
    (`crossgen-orders`, `replication-factor=2`, `min.insync.replicas=1`) with 10
    baseline messages:

    ```bash
    kubectl get nodes \
      -L node.kubernetes.io/instance-type,cloud.google.com/machine-family,cloud.google.com/gke-boot-disk,topology.kubernetes.io/zone
    PV1=$(kubectl get pvc kafka-data-kafka-cluster-1 -o jsonpath='{.spec.volumeName}')
    PV1_ZONE=$(kubectl get pv "${PV1}" -o jsonpath='{.spec.csi.volumeHandle}' | cut -d/ -f4)
    gcloud compute disks describe "${PV1}" \
      --zone="${PV1_ZONE}" \
      --project="${PROJECT_ID}" \
      --format="table(name,type.basename(),sizeGb)"
    bash ./kafka_data_continuity.sh init
    ```

    Confirm that `kafka-cluster-1` runs on `n2-standard-4` with a `pd-balanced`
    boot disk and 50 GiB `pd-balanced` data disk, and that `crossgen-orders`
    reports `Replicas: 0,1` and `Isr: 0,1` across both generations.

### Recover C4 capacity and run the Day-2 rebalancer

1.  In a second terminal positioned in `demo/`, start streaming live `acks=all`
    messages while leaving it running throughout the rebalance:

    ```bash
    bash ./kafka_data_continuity.sh produce
    ```

1.  In the first terminal, load `rebalance_capacity_watcher.sh` into a
    `ConfigMap` and apply `rebalancer-cronjob.yaml` (scheduled every 15 minutes
    with `*/15 * * * *`, opt-in annotation filtering
    `rebalance.gke.io/enabled=true`, and Direct Workload Identity Federation
    authentication):

    ```bash
    kubectl create configmap crossgen-rebalancer-script \
      --from-file=rebalance_capacity_watcher.sh=rebalance_capacity_watcher.sh \
      --dry-run=client -o yaml | kubectl apply -f -
    kubectl apply -f rebalancer-cronjob.yaml
    ```

1.  Trigger an immediate one-off job from the `CronJob` while zero free C4 slots
    exist to verify that the rebalancer authenticates through Workload Identity
    Federation, walks priorities `0 .. 1`, and defers safely (you can also run
    `DRY_RUN=true bash ./rebalance_capacity_watcher.sh` locally):

    ```bash
    kubectl create job --from=cronjob/crossgen-stateful-rebalancer rebalance-check-1
    kubectl wait --for=condition=Complete job/rebalance-check-1 --timeout=180s
    kubectl logs job/rebalance-check-1
    ```

1.  Expand the C4 reservation from 1 to 2 instances so preferred C4 capacity
    becomes available in `${ZONE}`:

    ```bash
    gcloud compute reservations update "${RES_NAME}" \
      --zone="${ZONE}" \
      --vm-count=2 \
      --project="${PROJECT_ID}"
    ```

1.  Instead of waiting up to 15 minutes for the next scheduled `CronJob` tick,
    trigger the automated Day-2 rebalancer job immediately to enforce
    `kafka-cluster-pdb`, quiesce `kafka-cluster-1`, snapshot its `pd-balanced`
    disk, wait for the idle `n2` node to scale down, and promote
    `kafka-cluster-1` onto a C4 node with `hyperdisk-balanced`:

    ```bash
    kubectl create job --from=cronjob/crossgen-stateful-rebalancer rebalance-run-1
    until kubectl get pods -l job-name=rebalance-run-1 --no-headers 2>/dev/null | grep -qE 'Running|Completed|Error|Failed'; do sleep 2; done
    kubectl logs -f job/rebalance-run-1
    ```

1.  Stop the producer in the second terminal (`Ctrl+C`), then verify full ISR
    recovery, zero sequence gaps, and promoted C4 and Hyperdisk state in the
    first terminal (and open the optional Cloud Monitoring dashboard to inspect
    the `n2` to `c4` transition):

    ```bash
    bash ./kafka_data_continuity.sh verify
    kubectl get nodes \
      -L node.kubernetes.io/instance-type,cloud.google.com/machine-family,cloud.google.com/gke-boot-disk
    PV1_NEW=$(kubectl get pvc kafka-data-kafka-cluster-1 -o jsonpath='{.spec.volumeName}')
    gcloud compute disks describe "${PV1_NEW}" \
      --zone="${ZONE}" \
      --project="${PROJECT_ID}" \
      --format="table(name,type.basename(),sizeGb,provisionedIops,provisionedThroughput)"
    gcloud compute reservations list \
      --project="${PROJECT_ID}" \
      --filter="name=${RES_NAME}"
    ```

    Confirm `0 gaps, 0 lost messages`, two `c4-standard-4` nodes backed by
    `hyperdisk-balanced` boot and data disks, zero `n2` nodes, and
    `IN_USE_COUNT=2` out of `COUNT=2`.

## Clean up the environment

To avoid ongoing charges, return to the project root, delete the Kubernetes demo
resources (and the Cloud Monitoring dashboard using the
`gcloud monitoring dashboards delete` command printed by the Agent Skill, if
deployed), and destroy the Terraform testbed:

```bash
cd ..
kubectl delete job rebalance-check-1 rebalance-run-1 --ignore-not-found
kubectl delete -f demo/rebalancer-cronjob.yaml --ignore-not-found
kubectl delete configmap crossgen-rebalancer-script --ignore-not-found
kubectl delete -f demo/kafka-cluster.yaml --ignore-not-found
kubectl delete pvc -l app=kafka --ignore-not-found
kubectl delete volumesnapshot -l rebalance.gke.io/managed-by=crossgen-stateful-rebalancer --ignore-not-found
kubectl delete lease crossgen-stateful-rebalancer-lock --ignore-not-found
kubectl delete volumesnapshotclass gke-pd-snapshot-class --ignore-not-found
kubectl delete volumeattributesclass hyperdisk-performance-vac --ignore-not-found
kubectl delete computeclass general-crossgen-cc general-crossgen-stateless-cc --ignore-not-found
kubectl delete sc dynamic-sc --ignore-not-found

terraform -chdir=terraform destroy \
  -var="project_id=${PROJECT_ID}" \
  -var="region=${REGION}"
```
