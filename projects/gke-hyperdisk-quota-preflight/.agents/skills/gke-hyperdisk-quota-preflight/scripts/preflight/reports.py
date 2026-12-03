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

"""JSON and Markdown assessment reports."""

from __future__ import annotations

import re
import string
from collections.abc import Iterable, Sequence
from typing import Any

from preflight.demand import DemandLine, aggregate_by_region
from preflight.models import TOOL_NAME, TOOL_VERSION
from preflight.plan import ScaleOutPlan
from preflight.quotas import QuotaCheck, ZonalCheck
from preflight.registry import (
    PreflightContext,
    ValidatorOutcome,
    collect_quota_requests,
    overall_status,
)
from preflight.values import format_number, single_line

# HTML comments in the report template, such as the markdownlint directives
# that the repository requires in skill Markdown files, with the whitespace
# that follows them. They are authoring notes, not report content.
TEMPLATE_COMMENT_PATTERN = re.compile(r"<!--.*?-->\s*", re.DOTALL)


def build_report(
    context: PreflightContext, outcomes: Sequence[ValidatorOutcome]
) -> dict[str, Any]:
    """Builds the JSON report.

    Args:
        context: Pre-flight context.
        outcomes: Validator outcomes.

    Returns:
        The JSON-serializable report.
    """
    return {
        "tool": TOOL_NAME,
        "toolVersion": TOOL_VERSION,
        "generatedAt": context.generated_at,
        "planName": context.plan.name,
        "headroomPercent": context.plan.headroom_percent,
        "quotaSource": context.quota_source,
        "overallStatus": overall_status(outcomes).name,
        "quotaChecks": [check.to_dict() for check in context.quota_checks],
        "zonalQuotaChecks": [check.to_dict() for check in context.zonal_checks],
        "demand": [line.to_dict() for line in context.demand_lines],
        "provisionedTotals": [
            {
                "projectId": project_id,
                "region": region,
                "provisionedGib": total.provisioned_gib,
                "provisionedIops": total.provisioned_iops,
                "provisionedThroughputMibps": (
                    total.provisioned_throughput_mibps
                ),
            }
            for (project_id, region), total in aggregate_by_region(
                context.plan, context.demand_lines
            ).items()
        ],
        "validators": [
            {
                "name": outcome.validator.name,
                "title": outcome.validator.title,
                "status": outcome.status.name,
                "findings": [f.to_dict() for f in outcome.result.findings],
            }
            for outcome in outcomes
        ],
        "quotaRequests": [
            request.to_dict(context.plan.contact_email)
            for request in collect_quota_requests(outcomes)
        ],
        "assumptions": [a.to_dict() for a in context.assumptions],
    }


def markdown_table(
    headers: Sequence[str], rows: Iterable[Sequence[Any]]
) -> str:
    """Renders a Markdown table.

    Args:
        headers: Column headers.
        rows: Table rows.

    Returns:
        The Markdown table.
    """

    def cell(value: Any) -> str:
        """Returns a value as one Markdown table cell with escaped pipes."""
        return single_line(str(value)).replace("|", "\\|")

    lines = [
        # Headers are fixed strings in this module, so only row cells need
        # escaping.
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    lines.extend("| " + " | ".join(cell(v) for v in row) + " |" for row in rows)
    return "\n".join(lines)


def quota_table(checks: Iterable[QuotaCheck]) -> str:
    """Renders the regional or zonal quota comparison table.

    Args:
        checks: Regional or zonal quota checks.

    Returns:
        The Markdown table.
    """
    rows = []
    for check in checks:
        if check.limit is None:
            status = "NOT REPORTED"
        else:
            status = "EXCEEDS LIMIT" if check.exceeds_limit else "WITHIN LIMIT"
        utilization = check.utilization_percent
        usage = format_number(check.usage)
        if isinstance(check, ZonalCheck) and check.usage_zone:
            usage = f"{usage} ({check.usage_zone})"
        rows.append(
            (
                f"`{check.project_id}`",
                f"`{check.region}`",
                f"`{check.metric.metric}` ({check.metric.unit})",
                f"{format_number(check.limit)} ({check.limit_source})",
                usage,
                f"{check.raw_demand:,}",
                f"{check.required:,}",
                format_number(check.projected_usage),
                "n/a" if utilization is None else f"{utilization:g}%",
                status,
            )
        )
    return markdown_table(
        (
            "Project",
            "Region",
            "Metric",
            "Limit (source)",
            "Usage",
            "Raw demand",
            "With headroom",
            "Projected usage",
            "Utilization",
            "Status",
        ),
        rows,
    )


def provisioned_totals_table(
    plan: ScaleOutPlan, lines: Iterable[DemandLine]
) -> str:
    """Renders the provisioned Hyperdisk Balanced totals per region.

    Args:
        plan: Scale-out plan.
        lines: Demand lines.

    Returns:
        The Markdown table.
    """
    return markdown_table(
        (
            "Project",
            "Region",
            "Provisioned GiB",
            "Provisioned IOPS",
            "Provisioned throughput (MiB/s)",
        ),
        (
            (
                f"`{project_id}`",
                f"`{region}`",
                f"{total.provisioned_gib:,}",
                f"{total.provisioned_iops:,}",
                f"{total.provisioned_throughput_mibps:,}",
            )
            for (project_id, region), total in aggregate_by_region(
                plan, lines
            ).items()
        ),
    )


def render_markdown_report(
    context: PreflightContext,
    outcomes: Sequence[ValidatorOutcome],
    template_text: str,
) -> str:
    """Renders the Markdown assessment report from the asset template.

    Args:
        context: Pre-flight context.
        outcomes: Validator outcomes.
        template_text: Content of assessment-report-template.md. The
            rendered report omits the HTML comments of the template.

    Returns:
        The Markdown report.
    """
    requests = collect_quota_requests(outcomes)
    demand_table = markdown_table(
        ("Cluster", "Kind", "Name", "Sizing basis", "GB", "IOPS", "MiB/s"),
        (
            (
                line.cluster,
                line.kind,
                f"`{line.name}`",
                line.basis,
                f"{line.demand.capacity_gb:,}",
                f"{line.demand.iops:,}",
                f"{line.demand.throughput_mibps:,}",
            )
            for line in context.demand_lines
        ),
    )
    findings_table = markdown_table(
        ("Validator", "Rule", "Severity", "Scope", "Finding", "Recommendation"),
        (
            (
                f"`{outcome.validator.name}`",
                f"`{finding.rule_id}`",
                finding.severity.name,
                finding.scope,
                finding.message,
                finding.recommendation or "None",
            )
            for outcome in outcomes
            for finding in outcome.result.findings
        ),
    )
    request_table = (
        markdown_table(
            ("Project", "Region", "Quota ID", "Current limit", "Requested"),
            (
                (
                    f"`{r.project_id}`",
                    f"`{r.region}`",
                    f"`{r.metric.quota_id}`",
                    format_number(r.current_limit),
                    f"{r.preferred_value:,} {r.metric.unit}",
                )
                for r in requests
            ),
        )
        if requests
        else "The plan needs no quota increase requests."
    )
    assumptions = (
        "\n".join(
            f"- **{a.severity.name}** {a.scope}: {a.message}"
            for a in context.assumptions
        )
        or "- None."
    )
    # substitute, unlike safe_substitute, fails on a placeholder without
    # a value instead of leaving it in the report. Template does not
    # rescan substituted values, so a $ in plan content stays literal.
    template = TEMPLATE_COMMENT_PATTERN.sub("", template_text)
    return string.Template(template).substitute(
        plan_name=context.plan.name,
        generated_at=context.generated_at,
        overall_status=overall_status(outcomes).name,
        quota_source=context.quota_source,
        headroom_percent=f"{context.plan.headroom_percent:g}",
        quota_table=quota_table(context.quota_checks),
        zonal_quota_table=quota_table(context.zonal_checks),
        provisioned_table=provisioned_totals_table(
            context.plan, context.demand_lines
        ),
        demand_table=demand_table,
        findings_table=findings_table,
        quota_request_table=request_table,
        assumptions=assumptions,
    )
