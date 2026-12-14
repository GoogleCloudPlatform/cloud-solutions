# Observability Queries & Telemetry Metrics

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

Use these Google Cloud Monitoring and PromQL queries to track storage driver
latency, node auto-provisioning timing, and dynamic IOPS operations. The skill
also bundles a ready-to-deploy Cloud Monitoring custom dashboard template in
`assets/monitoring-dashboard.json` covering these metrics and log filters.

## 1. GKE CSI Volume Attach/Detach Latency

Track PersistentVolume attachment duration to detect slow attachments during
node fallback:

```promql
histogram_quantile(0.95, sum(rate(storage_operation_duration_seconds_bucket{operation_name=~"volume_attach|volume_detach"}[5m])) by (le, operation_name))
```

## 2. Dynamic VolumeAttributesClass (VAC) Mutation Status

Monitor driver volume modification calls and identify rate limiting or failure
when modifying live IOPS/throughput:

```promql
sum(rate(csi_operations_seconds_count{operation_name="volume_modify"}[5m])) by (status)
```

## 3. Node Auto-Provisioning (NAP) Scale-Out Duration

Measure the time elapsed from unschedulable pod detection to node readiness
across fallback generations:

```promql
histogram_quantile(0.90, sum(rate(cluster_autoscaler_cluster_safe_to_autoscale_duration_seconds_bucket[5m])) by (le))
```

## 4. Hyperdisk Balanced Quota Utilization

Monitor regional Hyperdisk Balanced capacity (`HDB-TOTAL-GB`) usage against the
regional quota limit in Cloud Monitoring PromQL (consumer quota allocation
samples emit infrequently, so use a `24h` lookback):

```promql
max by (project_id, location) (
  last_over_time(
    serviceruntime_googleapis_com:quota_allocation_usage{
      monitored_resource="consumer_quota",
      project_id="<PROJECT_ID>",
      service="compute.googleapis.com",
      quota_metric="compute.googleapis.com/hyperdisk_balanced_total_storage",
      location="<REGION>"
    }[24h]
  )
)
```

```promql
max by (project_id, location) (
  last_over_time(
    serviceruntime_googleapis_com:quota_limit{
      monitored_resource="consumer_quota",
      project_id="<PROJECT_ID>",
      service="compute.googleapis.com",
      quota_metric="compute.googleapis.com/hyperdisk_balanced_total_storage",
      location="<REGION>"
    }[24h]
  )
)
```

For zonal IOPS (`HDB-TOTAL-IOPS`) and throughput (`HDB-TOTAL-THROUGHPUT`)
quotas, substitute `location="<ZONE>"` and query
`compute.googleapis.com/hyperdisk_balanced_total_provisioned_iops` or
`compute.googleapis.com/hyperdisk_balanced_total_provisioned_throughput`.

## 5. Custom ComputeClass fallback, status, and scheduling diagnostics

### ComputeClass priority status and scaling history

Inspect `status.priorityStatuses[].conditions` for `ProvisioningConstrained`
(zonal cooldown on specific pools) and `ProvisioningSuspended` (full-rule
backoff across all zones), alongside `scalingEventsHistory`:

```bash
kubectl get computeclass <COMPUTECLASS_NAME> -o jsonpath='{range .status.priorityStatuses[*]}Priority [{.identifier}]:{"\n"}{range .conditions[*]}  {.type}={.status} ({.reason}: {.message}){"\n"}{end}{end}'
```

### Pending pods and failed provisioning per ComputeClass (GKE 1.37+)

Monitor pending pods evaluated by Cluster Autoscaler (add `type="user_pod"` to
exclude system pods) and failed provisioning attempts in Cloud Monitoring
PromQL, filtered to `<CLUSTER_NAME>`:

```promql
sum by (entity_name, reason, type) (
  max_over_time(
    kubernetes_io:autoscaler_cluster_pending_pods_per_ccc{
      monitored_resource="k8s_entity",
      cluster_name="<CLUSTER_NAME>",
      entity_type="ComputeClass"
    }[5m]
  )
)
```

```promql
sum by (entity_name, reason) (
  increase(
    kubernetes_io:autoscaler_cluster_node_provisioning_failed_attempts_count_per_ccc{
      monitored_resource="k8s_entity",
      cluster_name="<CLUSTER_NAME>",
      entity_type="ComputeClass"
    }[5m]
  )
)
```

### Node startup and pod first-ready latencies

Track node provisioning and volume-attachment readiness latency across fallback
tiers in Cloud Monitoring PromQL:

```promql
quantile(
  0.95,
  max_over_time(
    kubernetes_io:node_latencies_startup{
      monitored_resource="k8s_node",
      cluster_name="<CLUSTER_NAME>"
    }[5m]
  )
)
```

```promql
quantile by (namespace_name) (
  0.95,
  max_over_time(
    kubernetes_io:pod_latencies_pod_first_ready{
      monitored_resource="k8s_pod",
      cluster_name="<CLUSTER_NAME>"
    }[5m]
  )
)
```

### Fallback node distribution by machine family

Detect nodes and stateful replicas running on fallback machine generations
across all GKE versions:

```promql
count by (label_cloud_google_com_compute_class, label_cloud_google_com_machine_family) (kube_node_labels)
```

```bash
kubectl get nodes -L cloud.google.com/compute-class,cloud.google.com/machine-family,disk-type.gke.io/hyperdisk-balanced,disk-type.gke.io/pd-balanced
```

### Cloud Logging filters for VolumeBinding and NotTriggerScaleUp

Surface PersistentVolume `nodeAffinity` mismatches (`disk-type.gke.io/*`) across
both existing node pools (`rejectedMigs`) and NAP scale-out
(`napFailureReasons`), alongside `NotTriggerScaleUp` events that persist beyond
Kubernetes's 1-hour event TTL:

```bash
gcloud logging read \
  'resource.type="k8s_cluster" AND resource.labels.cluster_name="<CLUSTER_NAME>" AND log_id("container.googleapis.com/cluster-autoscaler-visibility") AND (jsonPayload.noDecisionStatus.noScaleUp.unhandledPodGroups.rejectedMigs.reason.parameters="VolumeBinding" OR jsonPayload.noDecisionStatus.noScaleUp.unhandledPodGroups.napFailureReasons.messageId="no.scale.up.nap.pod.zonal.failing.predicates")' \
  --project="<PROJECT_ID>" \
  --format=json
```

```bash
gcloud logging read \
  'resource.labels.cluster_name="<CLUSTER_NAME>" AND log_id("events") AND jsonPayload.reason="NotTriggerScaleUp"' \
  --project="<PROJECT_ID>" \
  --format="table(timestamp,jsonPayload.involvedObject.name,jsonPayload.message)"
```
