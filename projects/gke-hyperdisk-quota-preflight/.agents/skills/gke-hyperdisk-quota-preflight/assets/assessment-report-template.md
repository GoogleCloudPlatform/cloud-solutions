# Hyperdisk Balanced quota pre-flight assessment report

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

## Summary

- **Scale-out plan:** $plan_name
- **Generated (UTC):** $generated_at
- **Overall status:** $overall_status
- **Quota source:** $quota_source
- **Safety headroom:** $headroom_percent percent

## Regional Hyperdisk Balanced quota

Projected usage adds the worst-case demand and the safety headroom to the
current regional usage. Hyperdisk Balanced High Availability volumes count
twice their size against the capacity quota. The free baseline of 3,000
input/output operations per second (IOPS) and 140 mebibytes per second (MiB/s)
for each volume does not count against the IOPS and throughput quotas.

$quota_table

## Zonal Hyperdisk Balanced performance quota

Each row assumes the worst case for one zone: all the regional IOPS and
throughput demand, with the safety headroom, lands in the busiest zone. The
usage column shows the busiest zone, and the limit column shows the smallest
zonal limit of the region. Only `--live` mode reads zonal limits. Spread the
nodes across zones to stay within a zonal limit that the worst case exceeds.

$zonal_quota_table

## Provisioned totals for pricing tools

Each row sums the Hyperdisk Balanced volumes that the plan provisions in one
project and region, without the safety headroom. The totals include the free
per-volume baseline, and Hyperdisk Balanced High Availability volumes count
once. Enter these values in the Google Cloud pricing tools for a cost
estimate.

$provisioned_table

## Worst-case demand by plan entry

Every node of a ComputeClass counts the largest Hyperdisk Balanced boot disk
across the priority rungs. Every StatefulSet replica counts each volume claim
template.

$demand_table

## Validator findings

$findings_table

## Quota increase requests

$quota_request_table

Review `request_quota_increases.sh` and `bulk_qir_payload.csv` before you
submit a request. The script lists every request and submits nothing until an
operator types `submit`.

## Sizing assumptions

$assumptions
