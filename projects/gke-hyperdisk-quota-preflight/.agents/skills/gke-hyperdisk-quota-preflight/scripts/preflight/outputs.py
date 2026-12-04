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

"""Asset templates and output artifacts of a pre-flight run.

The module renders the quota increase request (QIR) script and the bulk
CSV payload, and writes them with the reports.
"""

from __future__ import annotations

import csv
import functools
import io
import json
import os
import pathlib
import shlex
import stat
import string
from collections.abc import Mapping, Sequence

from preflight.models import QIR_FIELDS, PreflightError, QuotaRequest
from preflight.quotas import RegionQuota
from preflight.registry import (
    PreflightContext,
    ValidatorOutcome,
    collect_quota_requests,
)
from preflight.reports import build_report, render_markdown_report
from preflight.values import plain_number, single_line

QIR_CSV_COLUMNS = tuple(column for _, column in QIR_FIELDS)

# This module lives in scripts/preflight/, so the skill directory
# is two levels up.
SKILL_DIR = pathlib.Path(__file__).resolve().parents[2]
REPORT_TEMPLATE_PATH = SKILL_DIR / "assets" / "assessment-report-template.md"
QIR_SCRIPT_TEMPLATE_PATH = (
    SKILL_DIR / "assets" / "request-quota-increases-template.sh"
)

REPORT_JSON_NAME = "preflight_report.json"
REPORT_MARKDOWN_NAME = "preflight_report.md"
QIR_SCRIPT_NAME = "request_quota_increases.sh"
QIR_CSV_NAME = "bulk_qir_payload.csv"
QUOTA_SNAPSHOT_NAME = "quota_snapshot.json"

# Spreadsheets evaluate a cell that starts with one of these characters as a
# formula.
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


class ShellTemplate(string.Template):
    """string.Template variant with placeholders that do not collide with Bash.

    Placeholders use the @@name form, so Bash variables such as ${NAME} in the
    template stay untouched.
    """

    delimiter = "@@"


def render_qir_script(
    context: PreflightContext,
    requests: Sequence[QuotaRequest],
    template_text: str,
) -> str:
    """Renders the human-confirmed quota increase request script.

    The function collapses every substituted value to one line where it can
    reach a comment, and shell-quotes it, so plan content cannot inject
    commands into the script.

    Args:
        context: Pre-flight context.
        requests: Quota increase requests.
        template_text: Content of request-quota-increases-template.sh.

    Returns:
        The Bash script.
    """
    calls = [
        "add_request "
        + " ".join(
            shlex.quote(str(value))
            for value in (
                request.project_id,
                request.region,
                request.metric.quota_id,
                request.preferred_value,
                request.preference_id,
                request.justification,
            )
        )
        for request in requests
    ]
    return ShellTemplate(template_text).substitute(
        plan_name=shlex.quote(single_line(context.plan.name)),
        generated_at=shlex.quote(single_line(context.generated_at)),
        # The contact email lands in an assignment, not a comment, and the
        # plan parser restricts it to email address characters.
        contact_email=shlex.quote(context.plan.contact_email),
        requests=(
            "\n  ".join(calls)
            if calls
            # Bash rejects a function with an empty body, so emit the no-op
            # colon command when there are no requests.
            else ": # The pre-flight generated no quota increase requests."
        ),
    )


def csv_cell(value: object) -> object:
    """Returns a QIR field value as a bulk CSV cell.

    Args:
        value: QIR field value.

    Returns:
        The value. Floats become plain numbers, and strings that a spreadsheet
        would evaluate as a formula get a leading apostrophe.
    """
    # Quota limits and usage are floats. Write them as plain numbers so
    # that spreadsheets and reviewers do not see 81920.0 or exponent notation.
    if isinstance(value, float):
        return plain_number(value)
    # The plan parser already restricts every text field, so this guard only
    # keeps a future field from turning the payload into a formula.
    if isinstance(value, str) and value.startswith(CSV_FORMULA_PREFIXES):
        return f"'{value}"
    return value


def render_qir_csv(requests: Sequence[QuotaRequest], contact_email: str) -> str:
    """Renders the multi-project bulk quota increase request CSV payload.

    Args:
        requests: Quota increase requests.
        contact_email: Contact email for the requests, if any.

    Returns:
        The CSV content with a header row.
    """
    buffer = io.StringIO()
    # The csv module defaults to CRLF line endings. Use LF to match the
    # other generated files.
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(QIR_CSV_COLUMNS)
    for request in requests:
        writer.writerow(
            csv_cell(value) for value in request.field_values(contact_email)
        )
    return buffer.getvalue()


# Asset templates do not change while the process runs, so read
# each one at most once.
@functools.cache
def load_template(path: pathlib.Path) -> str:
    """Reads and caches an asset template.

    Args:
        path: Template path.

    Returns:
        The template content.

    Raises:
        PreflightError: If the CLI cannot read the template.
    """
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise PreflightError(f"Cannot read template {path}: {error}") from error


def write_output_file(
    path: pathlib.Path, content: str, executable: bool = False
) -> None:
    """Writes an output file without following a symbolic link.

    Args:
        path: Output file.
        content: File content.
        executable: Whether to add execute permission wherever the mode of
            the file grants read permission.

    Raises:
        OSError: If path is a symbolic link or the CLI cannot write it.
    """
    # O_NOFOLLOW fails on a symbolic link, so a link planted in the output
    # directory cannot redirect the write, or the chmod of the QIR script, to
    # a file elsewhere.
    descriptor = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o666
    )
    with open(descriptor, "w", encoding="utf-8") as stream:
        # Make the QIR script executable so that operators can run it
        # directly after they review it. Deriving the execute bits from the
        # read bits keeps the umask, or the mode of an existing file, in
        # effect: a 0077 umask yields 0700, not world-readable 0755.
        if executable:
            mode = stat.S_IMODE(os.fstat(descriptor).st_mode)
            os.fchmod(descriptor, mode | ((mode & 0o444) >> 2))
        stream.write(content)


def write_outputs(
    output_dir: pathlib.Path,
    context: PreflightContext,
    outcomes: Sequence[ValidatorOutcome],
    live_quotas: Mapping[tuple[str, str], RegionQuota] | None = None,
) -> dict[str, pathlib.Path]:
    """Writes the reports and quota increase request artifacts.

    Args:
        output_dir: Output directory, created when missing.
        context: Pre-flight context.
        outcomes: Validator outcomes.
        live_quotas: Live quotas to save as a reusable snapshot, if any.

    Returns:
        The written files keyed by file name.

    Raises:
        PreflightError: If a template is missing, output_dir is a symbolic
            link, or the CLI cannot write a file.
    """
    requests = collect_quota_requests(outcomes)
    # Render every file before writing any of them, so that a missing
    # template does not leave a partial set of outputs.
    contents = {
        REPORT_JSON_NAME: json.dumps(build_report(context, outcomes), indent=2)
        + "\n",
        REPORT_MARKDOWN_NAME: render_markdown_report(
            context, outcomes, load_template(REPORT_TEMPLATE_PATH)
        ),
        QIR_SCRIPT_NAME: render_qir_script(
            context, requests, load_template(QIR_SCRIPT_TEMPLATE_PATH)
        ),
        QIR_CSV_NAME: render_qir_csv(requests, context.plan.contact_email),
    }
    if live_quotas is not None:
        # Sort by project and region so that the snapshot is stable across
        # runs and diffs cleanly.
        documents = [
            live_quotas[key].to_document() for key in sorted(live_quotas)
        ]
        contents[QUOTA_SNAPSHOT_NAME] = json.dumps(documents, indent=2) + "\n"
    # O_NOFOLLOW protects only the files themselves, so also refuse an output
    # directory that is a symbolic link to somewhere else.
    if output_dir.is_symlink():
        raise PreflightError(
            f"Cannot write outputs: {output_dir} is a symbolic link."
        )
    paths = {}
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        # A snapshot from an earlier --live run would not match this run, so
        # remove it. unlink removes a symbolic link, not its target.
        if QUOTA_SNAPSHOT_NAME not in contents:
            (output_dir / QUOTA_SNAPSHOT_NAME).unlink(missing_ok=True)
        for name, content in contents.items():
            path = output_dir / name
            write_output_file(path, content, name == QIR_SCRIPT_NAME)
            paths[name] = path
    except OSError as error:
        raise PreflightError(f"Cannot write outputs: {error}") from error
    return paths
