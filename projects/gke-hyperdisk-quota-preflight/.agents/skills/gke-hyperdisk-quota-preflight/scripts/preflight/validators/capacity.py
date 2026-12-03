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

"""Validator of regional Hyperdisk Balanced quota ceilings."""

from __future__ import annotations

import math

from preflight.models import (
    CAPACITY,
    COMPUTE_SERVICE,
    DEFAULT_HDB_CEILING_GB,
    DEFAULT_HDB_CEILING_TIB,
    LIMIT_SOURCE_ASSUMED,
    Finding,
    QuotaRequest,
    Severity,
    ValidatorResult,
)
from preflight.quotas import QuotaCheck, ZonalCheck
from preflight.registry import PreflightContext, register_validator
from preflight.sizing import round_up
from preflight.values import format_number, single_line

# Stable rule IDs of validator findings.
RULE_HDB_CAPACITY_CEILING = "HDB-CAPACITY-CEILING"
RULE_HDB_LIMIT_UNVERIFIED = "HDB-LIMIT-UNVERIFIED"
RULE_HDB_DEFAULT_CEILING_EXCEEDED = "HDB-DEFAULT-CEILING-EXCEEDED"
RULE_HDB_PERFORMANCE_QUOTA = "HDB-PERFORMANCE-QUOTA"
RULE_HDB_SIZING_ASSUMPTION = "HDB-SIZING-ASSUMPTION"
RULE_HDB_ZONAL_PERFORMANCE_QUOTA = "HDB-ZONAL-PERFORMANCE-QUOTA"


def quota_request(context: PreflightContext, check: QuotaCheck) -> QuotaRequest:
    """Builds the quota increase request for a check that exceeds its limit.

    Args:
        context: Pre-flight context.
        check: Quota check that exceeds its limit.

    Returns:
        The quota increase request.
    """
    # Request a round value per metric, such as the next 1,024 GB, that still
    # covers the projected usage.
    preferred = round_up(check.projected_usage, check.metric.rounding)
    projected = math.ceil(check.projected_usage)
    unit = check.metric.unit
    justification = (
        f"GKE scale-out plan {single_line(context.plan.name)} needs "
        f"{projected:,} {unit} of {check.metric.label} in {check.region}: "
        f"{format_number(check.usage)} {unit} in use plus {check.required:,} "
        f"{unit} of worst-case demand with "
        f"{context.plan.headroom_percent:g}% safety headroom."
    )
    return QuotaRequest(
        project_id=check.project_id,
        region=check.region,
        metric=check.metric,
        # exceeds_limit is False for unreported limits, so the 0.0 fallback only
        # satisfies the float type.
        current_limit=check.limit if check.limit is not None else 0.0,
        current_usage=check.usage,
        projected_usage=projected,
        preferred_value=preferred,
        justification=justification,
    )


def describe_projection(context: PreflightContext, check: QuotaCheck) -> str:
    """Describes how projected usage compares with the limit of a check.

    Args:
        context: Pre-flight context.
        check: Quota check.

    Returns:
        A one-sentence description.
    """
    unit = check.metric.unit
    utilization = check.utilization_percent
    # Omit the percentage for unreported or unlimited limits, where
    # utilization_percent is None.
    suffix = (
        f" ({utilization:g}% of the limit)" if utilization is not None else ""
    )
    return (
        f"Projected {check.metric.metric} usage is "
        f"{format_number(check.projected_usage)} {unit}: "
        f"{format_number(check.usage)} {unit} in use plus "
        f"{check.raw_demand:,} {unit} of worst-case demand and "
        f"{check.required - check.raw_demand:,} {unit} of "
        f"{context.plan.headroom_percent:g}% safety headroom, against a "
        f"limit of {format_number(check.limit)} {unit}{suffix}."
    )


def evaluate_capacity_check(
    context: PreflightContext, check: QuotaCheck, result: ValidatorResult
) -> None:
    """Evaluates the HDB_TOTAL_GB check of one project and region.

    Args:
        context: Pre-flight context.
        check: Capacity quota check.
        result: Validator result to update.
    """
    scope = f"{check.project_id}/{check.region}"
    # Warn about the assumed limit, but still evaluate the projection against it
    # so that the report shows whether the plan fits the assumed ceiling.
    if check.limit_source == LIMIT_SOURCE_ASSUMED:
        result.findings.append(
            Finding(
                rule_id=RULE_HDB_LIMIT_UNVERIFIED,
                severity=Severity.WARN,
                scope=scope,
                message=(
                    f"The quota source reported no {CAPACITY.metric}. "
                    f"Assumed a {context.assumed_hdb_limit_gb:,} GB limit and "
                    "0 GB of current usage."
                ),
                recommendation=(
                    f"Confirm the limit with: gcloud quotas info describe "
                    f"{CAPACITY.quota_id} --service={COMPUTE_SERVICE} "
                    f"--project={check.project_id}"
                ),
            )
        )
    message = describe_projection(context, check)
    if check.exceeds_limit:
        request = quota_request(context, check)
        result.quota_requests.append(request)
        result.findings.append(
            Finding(
                rule_id=RULE_HDB_CAPACITY_CEILING,
                severity=Severity.FAIL,
                scope=scope,
                message=message,
                recommendation=(
                    f"Request {CAPACITY.quota_id} of at least "
                    f"{request.preferred_value:,} GB before the scale-out, or "
                    "reduce node targets, boot disk sizes, or volume sizes. "
                    "Node provisioning otherwise times out and resembles a "
                    "compute stockout."
                ),
            )
        )
        # The FAIL finding already covers the breach, so skip the
        # default-ceiling notice.
        return
    result.findings.append(
        Finding(RULE_HDB_CAPACITY_CEILING, Severity.PASS, scope, message)
    )
    # The plan fits a raised limit here, but other projects that keep the
    # default limit need the same increase before they run it.
    if check.projected_usage > DEFAULT_HDB_CEILING_GB:
        result.findings.append(
            Finding(
                rule_id=RULE_HDB_DEFAULT_CEILING_EXCEEDED,
                severity=Severity.INFO,
                scope=scope,
                message=(
                    "Projected usage exceeds the commonly observed "
                    f"{DEFAULT_HDB_CEILING_TIB} TiB "
                    f"({DEFAULT_HDB_CEILING_GB:,} GB) regional limit. The "
                    "current project has a higher limit."
                ),
                recommendation=(
                    "Request the same limit for every project that runs this "
                    "plan before it scales out."
                ),
            )
        )


def evaluate_performance_check(
    context: PreflightContext, check: QuotaCheck, result: ValidatorResult
) -> None:
    """Evaluates the HDB_TOTAL_IOPS or HDB_TOTAL_THROUGHPUT check.

    Args:
        context: Pre-flight context.
        check: IOPS or throughput quota check.
        result: Validator result to update.
    """
    scope = f"{check.project_id}/{check.region}"
    metric = check.metric
    demand = (
        f"Worst-case demand above the free per-volume baseline is "
        f"{check.required:,} {metric.unit} including headroom."
    )
    if check.limit is None:
        result.findings.append(
            Finding(
                rule_id=RULE_HDB_PERFORMANCE_QUOTA,
                severity=Severity.INFO,
                scope=scope,
                message=(
                    f"The quota source reported no regional {metric.metric}. "
                    f"{demand}"
                ),
                recommendation=(
                    f"Zonal {metric.zonal_quota_id} limits still apply."
                ),
            )
        )
    elif check.unlimited:
        result.findings.append(
            Finding(
                RULE_HDB_PERFORMANCE_QUOTA,
                Severity.PASS,
                scope,
                f"{metric.metric} is unlimited in the region. {demand}",
            )
        )
    elif check.exceeds_limit:
        request = quota_request(context, check)
        result.quota_requests.append(request)
        result.findings.append(
            Finding(
                rule_id=RULE_HDB_PERFORMANCE_QUOTA,
                severity=Severity.FAIL,
                scope=scope,
                message=describe_projection(context, check),
                recommendation=(
                    f"Request {metric.quota_id} of at least "
                    f"{request.preferred_value:,} {metric.unit}, or lower the "
                    "provisioned performance in the StorageClasses."
                ),
            )
        )
    else:
        result.findings.append(
            Finding(
                RULE_HDB_PERFORMANCE_QUOTA,
                Severity.PASS,
                scope,
                describe_projection(context, check),
            )
        )


def describe_zonal_projection(
    context: PreflightContext, check: ZonalCheck
) -> str:
    """Describes how worst-case single-zone usage compares with the limit.

    Args:
        context: Pre-flight context.
        check: Zonal quota check with a reported limit.

    Returns:
        A one-sentence description.
    """
    unit = check.metric.unit
    utilization = check.utilization_percent
    suffix = (
        f", {utilization:g}% of the limit" if utilization is not None else ""
    )
    busiest = f" ({check.usage_zone})" if check.usage_zone else ""
    return (
        f"Worst-case projected {check.metric.metric} usage in one zone is "
        f"{format_number(check.projected_usage)} {unit}: "
        f"{format_number(check.usage)} {unit} in use in the busiest "
        f"zone{busiest} plus all {check.raw_demand:,} {unit} of regional "
        f"worst-case demand and {check.required - check.raw_demand:,} {unit} "
        f"of {context.plan.headroom_percent:g}% safety headroom, against a "
        f"zonal limit of {format_number(check.limit)} {unit} "
        f"({check.limit_source}{suffix})."
    )


def evaluate_zonal_check(
    context: PreflightContext, check: ZonalCheck, result: ValidatorResult
) -> None:
    """Evaluates the worst-case zonal IOPS or throughput check.

    The finding never fails the run and never requests quota, because the
    plan does not name zones and spreading nodes across zones can avoid the
    breach.

    Args:
        context: Pre-flight context.
        check: Zonal IOPS or throughput quota check.
        result: Validator result to update.
    """
    scope = f"{check.project_id}/{check.region}"
    metric = check.metric
    if check.limit is None:
        result.findings.append(
            Finding(
                rule_id=RULE_HDB_ZONAL_PERFORMANCE_QUOTA,
                severity=Severity.INFO,
                scope=scope,
                message=(
                    f"The quota source reported no zonal {metric.metric} "
                    "limits. Worst-case demand in one zone is "
                    f"{check.required:,} {metric.unit} including headroom."
                ),
                recommendation=(
                    f"Run the CLI with --live, or confirm the limits with: "
                    f"gcloud quotas info describe {metric.zonal_quota_id} "
                    f"--service={COMPUTE_SERVICE} "
                    f"--project={check.project_id}"
                ),
            )
        )
    elif check.unlimited:
        result.findings.append(
            Finding(
                RULE_HDB_ZONAL_PERFORMANCE_QUOTA,
                Severity.PASS,
                scope,
                f"{metric.zonal_quota_id} is unlimited in every zone of the "
                f"region. Worst-case demand in one zone is "
                f"{check.required:,} {metric.unit} including headroom.",
            )
        )
    elif check.exceeds_limit:
        preferred = round_up(check.projected_usage, metric.rounding)
        zone_list = ", ".join(check.zones)
        zones = f" Zones of {check.region}: {zone_list}." if zone_list else ""
        result.findings.append(
            Finding(
                rule_id=RULE_HDB_ZONAL_PERFORMANCE_QUOTA,
                severity=Severity.WARN,
                scope=scope,
                message=describe_zonal_projection(context, check),
                recommendation=(
                    "Spread the nodes across zones, or request "
                    f"{metric.zonal_quota_id} of at least {preferred:,} "
                    f"{metric.unit} for each zone that the cluster "
                    f"uses.{zones} The CLI generates no request for this "
                    "quota because the plan does not name zones."
                ),
            )
        )
    else:
        result.findings.append(
            Finding(
                RULE_HDB_ZONAL_PERFORMANCE_QUOTA,
                Severity.PASS,
                scope,
                describe_zonal_projection(context, check),
            )
        )


@register_validator(
    title=(
        "Regional Hyperdisk Balanced quota ceiling "
        f"({DEFAULT_HDB_CEILING_TIB} TiB common limit)"
    ),
)
def check_regional_hyperdisk_80tib_ceiling(
    context: PreflightContext,
) -> ValidatorResult:
    """Validates projected usage against regional Hyperdisk Balanced quota.

    Exhausting the default regional capacity quota during a scale-out
    causes node provisioning timeouts that resemble compute stockouts.

    Args:
        context: Pre-flight context.

    Returns:
        Findings for every project and region, and the quota increase
        requests for quotas that the projected usage exceeds.
    """
    result = ValidatorResult()
    for check in context.quota_checks:
        if check.metric is CAPACITY:
            evaluate_capacity_check(context, check, result)
        else:
            evaluate_performance_check(context, check, result)
    for zonal_check in context.zonal_checks:
        evaluate_zonal_check(context, zonal_check, result)
    for assumption in context.assumptions:
        # Promote only WARN assumptions, a missing StorageClass that the
        # CLI sizes as Hyperdisk Balanced or a missing VolumeAttributesClass,
        # because the real demand can differ from the sizing that the checks
        # above evaluate.
        if assumption.severity >= Severity.WARN:
            result.findings.append(
                Finding(
                    rule_id=RULE_HDB_SIZING_ASSUMPTION,
                    severity=Severity.WARN,
                    scope=assumption.scope,
                    message=assumption.message,
                    recommendation=(
                        "Add the missing StorageClass or VolumeAttributesClass "
                        "manifest so the sizing reflects the real disk type "
                        "and performance."
                    ),
                )
            )
    return result
