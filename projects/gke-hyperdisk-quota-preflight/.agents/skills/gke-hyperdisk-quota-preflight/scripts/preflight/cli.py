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

"""Command-line interface of the pre-flight validator."""

from __future__ import annotations

import argparse
import datetime
import logging
import pathlib
from collections.abc import Mapping, Sequence

from preflight.demand import aggregate_by_region, compute_demand
from preflight.inputs import InputBudget, load_manifests, load_plan_bundle
from preflight.live_quota import (
    GcloudRunner,
    fetch_live_quotas,
    run_gcloud_json,
)
from preflight.models import (
    DEFAULT_HDB_CEILING_GB,
    DEFAULT_HEADROOM_PERCENT,
    EXIT_ERROR,
    EXIT_FAIL,
    EXIT_PASS,
    PreflightError,
    Severity,
)
from preflight.outputs import write_outputs
from preflight.plan import PlanOverrides, parse_plan
from preflight.quotas import (
    RegionQuota,
    build_quota_checks,
    build_zonal_checks,
    load_quota_snapshots,
)
from preflight.registry import (
    PreflightContext,
    ValidatorOutcome,
    overall_status,
    run_validators,
)
from preflight.storage import build_inventory
from preflight.validators import VALIDATORS
from preflight.values import MAX_INPUT_INTEGER, format_number, printable

LOGGER = logging.getLogger(__name__)


class PrintableFormatter(logging.Formatter):
    """Log formatter that escapes non-printable characters.

    Log messages repeat input file paths and gcloud output, which can contain
    terminal control sequences that rewrite or hide earlier output.
    """

    def format(self, record: logging.LogRecord) -> str:
        """Formats a record and escapes its non-printable characters.

        Args:
            record: Log record.

        Returns:
            The formatted record.
        """
        return printable(super().format(record))

    def formatMessage(self, record: logging.LogRecord) -> str:
        """Formats the message line and escapes its newlines.

        A newline in a file name or command output could otherwise forge a
        separate log line. Tracebacks keep their line breaks.

        Args:
            record: Log record.

        Returns:
            The formatted message on one line.
        """
        return super().formatMessage(record).replace("\n", "\\n")


def utc_timestamp() -> str:
    """Returns the current UTC time in ISO 8601 format."""
    now = datetime.datetime.now(tz=datetime.UTC)
    # Use second precision and a Z suffix instead of isoformat(), which
    # emits microseconds and +00:00, so report timestamps stay compact.
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_context(
    args: argparse.Namespace,
    runner: GcloudRunner = run_gcloud_json,
    generated_at: str | None = None,
) -> tuple[PreflightContext, dict[tuple[str, str], RegionQuota] | None]:
    """Loads all inputs and derives the data that validators evaluate.

    Args:
        args: Parsed command-line arguments.
        runner: Function that runs read-only gcloud commands.
        generated_at: Fixed timestamp, or None for the current time.

    Returns:
        A tuple of the context and the live quotas, or None when the quotas
        come from offline snapshots.

    Raises:
        PreflightError: If an input is invalid or discovery fails.
    """
    # Share one budget across the plan, manifest, and snapshot reads so
    # that many files cannot exceed the total input limit together.
    budget = InputBudget()
    raw_plan, embedded = load_plan_bundle(pathlib.Path(args.plan), budget)
    plan = parse_plan(
        raw_plan,
        PlanOverrides(
            project_id=args.project_id or "",
            region=args.region or "",
            headroom_percent=args.headroom_percent,
            contact_email=args.contact_email or "",
        ),
    )
    manifest_paths = [pathlib.Path(path) for path in args.manifests]
    # Manifests embedded in the plan describe the change under review, so they
    # replace discovered definitions that share the same identity.
    inventory = build_inventory(
        load_manifests(manifest_paths, budget) + embedded
    )
    lines, assumptions = compute_demand(plan, inventory)
    live_quotas = None
    if args.live:
        live_quotas = fetch_live_quotas(plan.project_regions(), runner)
        quotas = live_quotas
    else:
        quotas = load_quota_snapshots(
            [pathlib.Path(path) for path in args.quota_snapshot_json], budget
        )
    totals = aggregate_by_region(plan, lines)
    context = PreflightContext(
        plan=plan,
        inventory=inventory,
        demand_lines=lines,
        quota_checks=build_quota_checks(
            totals, quotas, plan.headroom_percent, args.assumed_hdb_limit_gb
        ),
        zonal_checks=build_zonal_checks(totals, quotas, plan.headroom_percent),
        assumptions=assumptions,
        quota_source="live" if args.live else "snapshot",
        assumed_hdb_limit_gb=args.assumed_hdb_limit_gb,
        generated_at=generated_at or utc_timestamp(),
    )
    return context, live_quotas


def positive_int(value: str) -> int:
    """Parses a positive integer command-line argument.

    Args:
        value: Argument value.

    Returns:
        The integer.

    Raises:
        argparse.ArgumentTypeError: If the value is not an integer between 1
            and MAX_INPUT_INTEGER.
    """
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not an integer"
        ) from error
    if number <= 0:
        raise argparse.ArgumentTypeError(f"{value!r} must be positive")
    if number > MAX_INPUT_INTEGER:
        raise argparse.ArgumentTypeError(
            f"{value!r} must be at most {MAX_INPUT_INTEGER:,}"
        )
    return number


def build_argument_parser() -> argparse.ArgumentParser:
    """Returns the command-line argument parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Validate the worst-case regional Hyperdisk Balanced demand of a "
            "GKE scale-out plan against quota."
        )
    )
    parser.add_argument(
        "--plan",
        required=True,
        help=(
            "Scale-out plan (JSON or YAML). Manifests embedded in a YAML plan "
            "replace --manifests definitions that have the same name."
        ),
    )
    parser.add_argument(
        "--manifests",
        action="extend",
        nargs="+",
        default=[],
        metavar="PATH",
        help=(
            "Kubernetes manifest files, directories, or kubectl output. Later "
            "paths replace definitions from earlier paths."
        ),
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--live",
        action="store_true",
        help="Read live quota with read-only gcloud commands.",
    )
    source.add_argument(
        "--quota-snapshot-json",
        action="extend",
        nargs="+",
        metavar="PATH",
        help="Offline gcloud compute regions describe JSON snapshots.",
    )
    parser.add_argument("--project-id", help="Override every cluster project.")
    parser.add_argument("--region", help="Override every cluster region.")
    parser.add_argument(
        "--headroom-percent",
        type=float,
        help=(
            "Safety headroom added to worst-case demand. Defaults to the plan "
            f"value or {DEFAULT_HEADROOM_PERCENT:g}."
        ),
    )
    parser.add_argument(
        "--assumed-hdb-limit-gb",
        type=positive_int,
        default=DEFAULT_HDB_CEILING_GB,
        help="Capacity limit to assume when quota omits HDB_TOTAL_GB.",
    )
    parser.add_argument(
        "--contact-email", help="Contact email for quota increase requests."
    )
    parser.add_argument(
        "--output-dir",
        default="preflight-output",
        help="Directory for reports and quota increase request artifacts.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Logging verbosity.",
    )
    return parser


def log_summary(
    context: PreflightContext,
    outcomes: Sequence[ValidatorOutcome],
    paths: Mapping[str, pathlib.Path],
) -> None:
    """Logs the pre-flight verdict, blocking findings, and output files.

    Args:
        context: Pre-flight context.
        outcomes: Validator outcomes.
        paths: Written files keyed by file name.
    """
    for check in context.quota_checks:
        LOGGER.info(
            "%s/%s %s: projected %s of %s %s",
            check.project_id,
            check.region,
            check.metric.metric,
            format_number(check.projected_usage),
            format_number(check.limit),
            check.metric.unit,
        )
    for outcome in outcomes:
        for finding in outcome.result.findings:
            if finding.severity >= Severity.WARN:
                LOGGER.warning(
                    "%s %s %s: %s",
                    finding.severity.name,
                    finding.rule_id,
                    finding.scope,
                    finding.message,
                )
    for path in paths.values():
        LOGGER.info("Wrote %s", path)
    LOGGER.info("Overall pre-flight status: %s", overall_status(outcomes).name)


def main(
    argv: Sequence[str] | None = None,
    runner: GcloudRunner = run_gcloud_json,
) -> int:
    """Runs the pre-flight CLI.

    Args:
        argv: Command-line arguments without the program name.
        runner: Function that runs read-only gcloud commands.

    Returns:
        0 when no validator fails, 1 when a validator fails, and 2 for input
        or discovery errors.
    """
    args = build_argument_parser().parse_args(argv)
    handler = logging.StreamHandler()
    handler.setFormatter(PrintableFormatter("%(levelname)s: %(message)s"))
    logging.basicConfig(
        level=getattr(logging, args.log_level), handlers=[handler]
    )
    try:
        context, live_quotas = build_context(args, runner)
        outcomes = run_validators(context, VALIDATORS)
        paths = write_outputs(
            pathlib.Path(args.output_dir), context, outcomes, live_quotas
        )
    # PreflightError covers expected input and discovery problems, so
    # log only the message without a traceback, and return a distinct
    # exit code that callers can tell apart from a failed validator.
    except PreflightError as error:
        LOGGER.error("%s", error)
        return EXIT_ERROR
    log_summary(context, outcomes, paths)
    # WARN findings appear in the reports but do not fail the run.
    if overall_status(outcomes) is Severity.FAIL:
        return EXIT_FAIL
    return EXIT_PASS
