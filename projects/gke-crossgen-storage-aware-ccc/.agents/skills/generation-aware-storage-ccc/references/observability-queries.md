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
latency, node auto-provisioning timing, and dynamic IOPS operations.

## 1. GKE CSI Volume Attach/Detach Latency

Track PersistentVolume attachment duration to detect slow attachments during
node fallback:

```promql
histogram_quantile(0.95, sum(rate(storage_operation_duration_seconds_bucket{operation_name=~"volume_attach|volume_detach"}[5m])) by (le, operation_name))
```

In Google Cloud Monitoring MQL:

```mql
fetch k8s_node
| metric 'kubernetes.io/internal/addons/storage/csi_operation_duration_seconds'
| filter operation_name == 'volume_attach'
| group_by [operation_name], 5m, percentile(95)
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

## 4. Hyperdisk IOPS vs. Quota Utilization

Monitor regional Hyperdisk Balanced provisioned gigabytes against regional quota
ceiling:

```mql
fetch consumer_quota
| metric 'quota.googleapis.com/allocation/usage'
| filter resource_name =~ '.*HYPERDISK_BALANCED_GB.*'
| group_by [resource_name], 1h, max(val())
```
