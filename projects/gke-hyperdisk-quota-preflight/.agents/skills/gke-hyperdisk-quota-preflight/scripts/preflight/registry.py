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

"""Validator plugin registry and the context that validators evaluate."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable, Iterable, Sequence

from preflight.demand import DemandLine
from preflight.models import (
    Assumption,
    Finding,
    QuotaRequest,
    Severity,
    ValidatorResult,
)
from preflight.plan import ScaleOutPlan
from preflight.quotas import QuotaCheck, ZonalCheck
from preflight.specs import Inventory

LOGGER = logging.getLogger(__name__)


@dataclasses.dataclass
class PreflightContext:
    """Inputs and derived data that validators evaluate.

    Attributes:
        plan: Parsed scale-out plan.
        inventory: Parsed Kubernetes objects. The built-in validator reads
            the derived demand and quota checks instead, but new validators
            can inspect the manifests through this field.
        demand_lines: Worst-case demand per plan entry.
        quota_checks: Projected usage against regional quota.
        zonal_checks: Worst-case single-zone usage against zonal quota.
        assumptions: Sizing assumptions to disclose.
        quota_source: "live" or "snapshot".
        assumed_hdb_limit_gb: Capacity limit assumed for unreported quota.
        generated_at: UTC timestamp of the run.
    """

    plan: ScaleOutPlan
    inventory: Inventory
    demand_lines: list[DemandLine]
    quota_checks: list[QuotaCheck]
    zonal_checks: list[ZonalCheck]
    assumptions: list[Assumption]
    quota_source: str
    assumed_hdb_limit_gb: int
    generated_at: str


ValidatorFunction = Callable[[PreflightContext], ValidatorResult]


@dataclasses.dataclass(frozen=True)
class Validator:
    """Registered validator plugin.

    Attributes:
        name: Validator function name.
        title: Human-readable validator title.
        check: Function that evaluates a PreflightContext.
    """

    name: str
    title: str
    check: ValidatorFunction


@dataclasses.dataclass(frozen=True)
class ValidatorOutcome:
    """Result of running one validator."""

    validator: Validator
    result: ValidatorResult

    @property
    def status(self) -> Severity:
        """Returns the most severe finding severity of the validator."""
        return status_from_findings(self.result.findings)


VALIDATORS: list[Validator] = []


def register_validator(
    title: str,
) -> Callable[[ValidatorFunction], ValidatorFunction]:
    """Returns a decorator that appends a validator to VALIDATORS.

    Args:
        title: Human-readable validator title.

    Returns:
        A decorator that registers the function and returns it unchanged. The
        decorator raises ValueError if a validator with the same function name
        is already registered.
    """

    def decorator(function: ValidatorFunction) -> ValidatorFunction:
        """Registers function as a validator and returns it unchanged."""
        # Reports identify validators by function name, so names must be unique.
        if any(v.name == function.__name__ for v in VALIDATORS):
            raise ValueError(
                f"A validator named {function.__name__} is already registered."
            )
        VALIDATORS.append(
            Validator(name=function.__name__, title=title, check=function)
        )
        return function

    return decorator


def status_from_findings(findings: Iterable[Finding]) -> Severity:
    """Returns the report status that a set of findings produces.

    Args:
        findings: Findings to evaluate.

    Returns:
        FAIL or WARN when such findings exist, otherwise PASS.
    """
    worst = max((finding.severity for finding in findings), default=None)
    # INFO findings are advisory and do not degrade the status.
    if worst is None or worst <= Severity.INFO:
        return Severity.PASS
    return worst


def run_validators(
    context: PreflightContext,
    validators: Sequence[Validator] | None = None,
) -> list[ValidatorOutcome]:
    """Runs validators in registration order.

    Args:
        context: Pre-flight context.
        validators: Validators to run. Defaults to VALIDATORS.

    Returns:
        The outcome of every validator.
    """
    selected = VALIDATORS if validators is None else validators
    outcomes = []
    for validator in selected:
        LOGGER.info("Running %s (%s)", validator.name, validator.title)
        outcomes.append(ValidatorOutcome(validator, validator.check(context)))
    return outcomes


def overall_status(outcomes: Iterable[ValidatorOutcome]) -> Severity:
    """Returns the overall pre-flight status.

    Args:
        outcomes: Validator outcomes.

    Returns:
        FAIL, WARN, or PASS.
    """
    return status_from_findings(
        finding for outcome in outcomes for finding in outcome.result.findings
    )


def collect_quota_requests(
    outcomes: Iterable[ValidatorOutcome],
) -> list[QuotaRequest]:
    """Returns the quota increase requests of all validators, sorted.

    Args:
        outcomes: Validator outcomes.

    Returns:
        The quota increase requests.
    """
    requests = [
        request
        for outcome in outcomes
        for request in outcome.result.quota_requests
    ]
    # Sort so that the QIR script and the CSV payload are deterministic
    # regardless of validator order.
    return sorted(
        requests, key=lambda r: (r.project_id, r.region, r.metric.quota_id)
    )
