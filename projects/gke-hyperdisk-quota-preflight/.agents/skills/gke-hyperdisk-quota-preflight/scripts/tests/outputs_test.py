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

"""Tests of reports, the QIR script, and the QIR CSV."""

import csv
import dataclasses
import errno
import io
import json
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import unittest

from preflight.models import (
    CAPACITY,
    HDB,
    HDB_HA,
    QIR_FIELDS,
    PreflightError,
    QuotaRequest,
)
from preflight.outputs import (
    CSV_FORMULA_PREFIXES,
    QIR_CSV_COLUMNS,
    QIR_CSV_NAME,
    QIR_SCRIPT_NAME,
    QUOTA_SNAPSHOT_NAME,
    REPORT_JSON_NAME,
    REPORT_MARKDOWN_NAME,
    csv_cell,
    load_template,
    render_qir_csv,
    write_outputs,
)
from preflight.quotas import RegionQuota, load_quota_snapshots
from preflight.registry import run_validators
from preflight.sizing import HDB_BASELINE_IOPS, hyperdisk_volume_demand
from preflight.values import plain_number

from .helpers import (
    compute_class,
    make_context,
    plan_dict,
    region_document,
    rung,
)


class OutputRenderingTest(unittest.TestCase):
    """Tests of the reports, the QIR script, and the QIR CSV payload."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.output_dir = pathlib.Path(self.temp_dir.name) / "out"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def render(
        self,
        nodes: int,
        plan_name: str = "test-plan",
        limit: float = 1000.0,
        contact_email: str = "team@example.com",
    ) -> dict[str, pathlib.Path]:
        """Runs the validators for n4 nodes and writes every output artifact."""
        context = make_context(
            [compute_class("cc", rung("n4", HDB, 100))],
            plan_dict([("cc", nodes)], contactEmail=contact_email),
            [region_document(("HDB_TOTAL_GB", limit, 0.0))],
        )
        # The parser rejects hostile plan names. Set the name after parsing so
        # that the rendering tests also prove that the script quotes values as
        # a second line of defense.
        context.plan = dataclasses.replace(context.plan, name=plan_name)
        outcomes = run_validators(context)
        quota = RegionQuota("example-project", "us-central1")
        return write_outputs(
            self.output_dir,
            context,
            outcomes,
            {("example-project", "us-central1"): quota},
        )

    def run_script(
        self, path: pathlib.Path, *args: str
    ) -> subprocess.CompletedProcess[str]:
        """Runs a generated QIR script with bash and no standard input."""
        return subprocess.run(
            ["bash", str(path), *args],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )

    def test_reports_and_payloads(self) -> None:
        paths = self.render(nodes=10)
        self.assertEqual(
            sorted(paths),
            sorted(
                [
                    REPORT_JSON_NAME,
                    REPORT_MARKDOWN_NAME,
                    QIR_SCRIPT_NAME,
                    QIR_CSV_NAME,
                    QUOTA_SNAPSHOT_NAME,
                ]
            ),
        )
        report = json.loads(paths[REPORT_JSON_NAME].read_text())
        self.assertEqual(report["overallStatus"], "FAIL")
        # 10 x 100 GB x 1.2 = 1,200 GB exceeds the 1,000 GB limit and rounds
        # up to 2 x 1,024 = 2,048 GB.
        self.assertEqual(report["quotaRequests"][0]["preferredValue"], 2048)
        markdown = paths[REPORT_MARKDOWN_NAME].read_text()
        # The report omits the markdownlint comments of the template.
        self.assertTrue(
            markdown.startswith(
                "# Hyperdisk Balanced quota pre-flight assessment report\n\n"
                "## Summary\n\n"
            )
        )
        self.assertNotIn("<!--", markdown)
        self.assertNotIn("$", markdown)
        rows = list(
            csv.DictReader(io.StringIO(paths[QIR_CSV_NAME].read_text()))
        )
        self.assertEqual(rows[0]["quota_id"], "HDB-TOTAL-GB-per-project-region")
        self.assertEqual(rows[0]["contact_email"], "team@example.com")
        self.assertTrue(os.access(paths[QIR_SCRIPT_NAME], os.X_OK))
        snapshot = load_quota_snapshots([paths[QUOTA_SNAPSHOT_NAME]])
        self.assertIn(("example-project", "us-central1"), snapshot)

    def test_provisioned_totals_for_pricing_tools(self) -> None:
        demand = hyperdisk_volume_demand(
            HDB_HA, 100, iops=5000, throughput_mibps=300
        )
        # High availability doubles the quota capacity, but pricing tools
        # see the 100 GiB volume size.
        self.assertEqual(demand.capacity_gb, 200)
        self.assertEqual(
            (
                demand.provisioned_gib,
                demand.provisioned_iops,
                demand.provisioned_throughput_mibps,
            ),
            (100, 5000, 300),
        )
        paths = self.render(nodes=10)
        report = json.loads(paths[REPORT_JSON_NAME].read_text(encoding="utf-8"))
        totals = report["provisionedTotals"]
        self.assertEqual(len(totals), 1)
        gib = totals[0]["provisionedGib"]
        iops = totals[0]["provisionedIops"]
        throughput = totals[0]["provisionedThroughputMibps"]
        self.assertEqual(
            gib, sum(line["capacityGb"] for line in report["demand"])
        )
        self.assertGreaterEqual(iops, HDB_BASELINE_IOPS)
        markdown = paths[REPORT_MARKDOWN_NAME].read_text(encoding="utf-8")
        self.assertIn("## Provisioned totals for pricing tools", markdown)
        self.assertIn(
            f"| {gib:,} | {iops:,} | {throughput:,} |",
            markdown,
        )

    def test_json_and_csv_share_the_qir_fields(self) -> None:
        paths = self.render(nodes=10)
        report = json.loads(paths[REPORT_JSON_NAME].read_text(encoding="utf-8"))
        rows = list(
            csv.reader(
                io.StringIO(paths[QIR_CSV_NAME].read_text(encoding="utf-8"))
            )
        )
        justification = (
            "GKE scale-out plan test-plan needs 1,200 GB of Hyperdisk "
            "Balanced capacity in us-central1: 0 GB in use plus 1,200 GB of "
            "worst-case demand with 20% safety headroom."
        )
        values = [
            "example-project",
            "us-central1",
            "compute.googleapis.com",
            "HDB-TOTAL-GB-per-project-region",
            "region=us-central1",
            "GB",
            1000.0,
            0.0,
            1200,
            2048,
            "hd-preflight-hdb-total-gb-us-central1",
            "team@example.com",
            justification,
        ]
        self.assertEqual(
            report["quotaRequests"],
            [dict(zip((key for key, _ in QIR_FIELDS), values, strict=True))],
        )
        # The CSV writes the float limit and usage as plain integers.
        csv_values = [str(value) for value in values]
        csv_values[6:8] = ["1000", "0"]
        self.assertEqual(rows, [list(QIR_CSV_COLUMNS), csv_values])

    def test_unreadable_template_and_unwritable_outputs(self) -> None:
        missing = pathlib.Path(self.temp_dir.name) / "missing.md"
        with self.assertRaises(PreflightError) as caught:
            load_template(missing)
        self.assertTrue(
            str(caught.exception).startswith(
                f"Cannot read template {missing}: "
            )
        )
        blocker = pathlib.Path(self.temp_dir.name) / "blocker"
        blocker.write_text("x", encoding="utf-8")
        # A regular file in the output path makes mkdir fail with OSError.
        self.output_dir = blocker / "out"
        with self.assertRaisesRegex(PreflightError, "^Cannot write outputs: "):
            self.render(nodes=10)

    def test_outputs_do_not_follow_symbolic_links(self) -> None:
        victim = pathlib.Path(self.temp_dir.name) / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        victim.chmod(0o600)
        self.output_dir.mkdir()
        link = self.output_dir / QIR_SCRIPT_NAME
        link.symlink_to(victim)
        with self.assertRaises(PreflightError) as caught:
            self.render(nodes=10)
        self.assertEqual(
            str(caught.exception),
            f"Cannot write outputs: [Errno {errno.ELOOP}] "
            f"{os.strerror(errno.ELOOP)}: '{link}'",
        )
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")
        self.assertEqual(stat.S_IMODE(victim.stat().st_mode), 0o600)

    def test_offline_run_removes_a_stale_snapshot(self) -> None:
        self.render(nodes=10)
        snapshot = self.output_dir / QUOTA_SNAPSHOT_NAME
        self.assertTrue(snapshot.exists())
        context = make_context(
            [compute_class("cc", rung("n4", HDB, 100))],
            plan_dict([("cc", 10)]),
            [region_document(("HDB_TOTAL_GB", 1000.0, 0.0))],
        )
        paths = write_outputs(self.output_dir, context, run_validators(context))
        self.assertNotIn(QUOTA_SNAPSHOT_NAME, paths)
        self.assertFalse(snapshot.exists())
        # A planted link is removed without touching its target.
        target = pathlib.Path(self.temp_dir.name) / "keep.json"
        target.write_text("keep", encoding="utf-8")
        snapshot.symlink_to(target)
        write_outputs(self.output_dir, context, run_validators(context))
        self.assertFalse(snapshot.is_symlink())
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_output_directory_must_not_be_a_symbolic_link(self) -> None:
        target = pathlib.Path(self.temp_dir.name) / "target"
        target.mkdir()
        self.output_dir.symlink_to(target, target_is_directory=True)
        with self.assertRaises(PreflightError) as caught:
            self.render(nodes=10)
        self.assertEqual(
            str(caught.exception),
            f"Cannot write outputs: {self.output_dir} is a symbolic link.",
        )
        self.assertEqual(list(target.iterdir()), [])

    def test_script_mode_respects_the_umask(self) -> None:
        for umask, expected in ((0o022, 0o755), (0o077, 0o700), (0o027, 0o750)):
            with self.subTest(umask=oct(umask)):
                shutil.rmtree(self.output_dir, ignore_errors=True)
                previous = os.umask(umask)
                try:
                    paths = self.render(nodes=10)
                finally:
                    os.umask(previous)
                self.assertEqual(
                    stat.S_IMODE(paths[QIR_SCRIPT_NAME].stat().st_mode),
                    expected,
                )
                # Only the script gains execute permission.
                self.assertEqual(
                    stat.S_IMODE(paths[REPORT_JSON_NAME].stat().st_mode),
                    0o666 & ~umask,
                )

    def test_rerun_resets_only_the_script_mode(self) -> None:
        self.output_dir.mkdir()
        for name in (QIR_SCRIPT_NAME, REPORT_JSON_NAME):
            (self.output_dir / name).write_text("old", encoding="utf-8")
            (self.output_dir / name).chmod(0o600)
        paths = self.render(nodes=10)
        script = paths[QIR_SCRIPT_NAME]
        report = paths[REPORT_JSON_NAME]
        # The script gains execute permission only where the operator's mode
        # grants read permission.
        self.assertEqual(stat.S_IMODE(script.stat().st_mode), 0o700)
        # The report keeps the mode that the operator chose.
        self.assertEqual(stat.S_IMODE(report.stat().st_mode), 0o600)
        content = script.read_text(encoding="utf-8")
        self.assertTrue(content.startswith("#!/usr/bin/env bash\n"))
        report_json = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(report_json["overallStatus"], "FAIL")

    def test_csv_cells_cannot_start_formulas(self) -> None:
        for prefix in CSV_FORMULA_PREFIXES:
            with self.subTest(prefix=prefix):
                self.assertEqual(
                    csv_cell(f"{prefix}SUM(1)"), f"'{prefix}SUM(1)"
                )
        self.assertEqual(csv_cell("team@example.com"), "team@example.com")
        self.assertEqual(csv_cell(81920.0), "81920")
        self.assertEqual(csv_cell(2048), 2048)
        request = QuotaRequest(
            project_id="example-project",
            region="us-central1",
            metric=CAPACITY,
            current_limit=1000.0,
            current_usage=0.0,
            projected_usage=1200,
            preferred_value=2048,
            justification='=HYPERLINK("https://example.com")',
        )
        rows = list(csv.reader(io.StringIO(render_qir_csv([request], ""))))
        self.assertEqual(
            rows[1][-2:], ["", '\'=HYPERLINK("https://example.com")']
        )

    def test_csv_keeps_large_values_exact(self) -> None:
        paths = self.render(nodes=20000, limit=1234567.0)
        rows = list(
            csv.DictReader(io.StringIO(paths[QIR_CSV_NAME].read_text()))
        )
        self.assertEqual(rows[0]["current_limit"], "1234567")
        self.assertEqual(rows[0]["current_usage"], "0")
        self.assertEqual(plain_number(1.5), "1.5")

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    def test_script_dry_run_lists_requests(self) -> None:
        script = self.render(nodes=10)[QIR_SCRIPT_NAME]
        usage_line = f"Usage: {script} [--dry-run | --validate-only]\n"
        for args in (("-n",), ("--dry-run", "--validate-only")):
            with self.subTest(args=args):
                rejected = self.run_script(script, *args)
                self.assertEqual(
                    (rejected.returncode, rejected.stderr), (2, usage_line)
                )
        for flag in ("-h", "--help"):
            with self.subTest(flag=flag):
                usage = self.run_script(script, flag)
                self.assertEqual(
                    (usage.returncode, usage.stdout, usage.stderr),
                    (0, usage_line, ""),
                )
        syntax = subprocess.run(
            ["bash", "-n", str(script)], check=False, capture_output=True
        )
        self.assertEqual(syntax.returncode, 0)
        result = self.run_script(script, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        # update --allow-missing with the deterministic ID is what makes
        # reruns create missing preferences and update existing ones.
        self.assertIn(
            "DRY RUN: gcloud quotas preferences update "
            "hd-preflight-hdb-total-gb-us-central1 ",
            result.stdout,
        )
        self.assertIn(" --allow-missing ", result.stdout)
        self.assertNotIn("--preference-id", result.stdout)
        self.assertNotIn("--validate-only", result.stdout)
        self.assertNotIn("quota-decrease", result.stdout)
        self.assertIn(
            "--quota-id=HDB-TOTAL-GB-per-project-region", result.stdout
        )
        self.assertIn("--preferred-value=2048", result.stdout)
        self.assertIn("--email=team@example.com", result.stdout)
        self.assertEqual(
            result.stdout.splitlines()[-1],
            "Dry run: the script submitted no quota preferences.",
        )

    def fake_gcloud_env(
        self, exit_code: int = 0, existing_preference: str = ""
    ) -> tuple[dict[str, str], pathlib.Path]:
        """Returns an environment with a gcloud stub and its call log.

        The stub prints existing_preference for quotas preferences list, which
        simulates a preference that already exists under another ID.
        """
        fake_bin = pathlib.Path(self.temp_dir.name) / "bin"
        fake_bin.mkdir(exist_ok=True)
        calls = fake_bin / "calls.log"
        (fake_bin / "gcloud").write_text(
            f'#!/bin/sh\necho "$*" >> "{calls}"\n'
            'if [ "$3" = "list" ]; then\n'
            f"  printf '%s' '{existing_preference}'\n"
            "fi\n"
            f"exit {exit_code}\n",
            encoding="utf-8",
        )
        (fake_bin / "gcloud").chmod(0o755)
        search_path = os.environ.get("PATH", "")
        return {**os.environ, "PATH": f"{fake_bin}:{search_path}"}, calls

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    def test_script_refuses_piped_confirmation(self) -> None:
        script = self.render(nodes=10)[QIR_SCRIPT_NAME]
        env, calls = self.fake_gcloud_env()
        for answer in ("submit\n", "no\n", ""):
            with self.subTest(answer=answer):
                result = subprocess.run(
                    ["bash", str(script)],
                    check=False,
                    capture_output=True,
                    text=True,
                    input=answer,
                    env=env,
                )
                self.assertEqual(result.returncode, 1)
                # The terminal check runs before any gcloud call, including
                # the read-only preference lookup.
                self.assertEqual(
                    result.stderr,
                    "Refusing: standard input is not a terminal. Run the "
                    "script in an interactive terminal. The script submitted "
                    "no quota preferences.\n",
                )
                self.assertFalse(calls.exists())

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    @unittest.skipUnless(hasattr(os, "openpty"), "pseudo-terminals unsupported")
    def test_script_requires_typed_confirmation_in_terminal(self) -> None:
        script = self.render(nodes=10)[QIR_SCRIPT_NAME]
        env, calls = self.fake_gcloud_env()
        for answer, returncode in (("no\n", 1), ("submit\n", 0)):
            with self.subTest(answer=answer):
                primary, secondary = os.openpty()
                try:
                    os.write(primary, answer.encode("utf-8"))
                    result = subprocess.run(
                        ["bash", str(script)],
                        check=False,
                        capture_output=True,
                        text=True,
                        stdin=secondary,
                        env=env,
                        timeout=30,
                    )
                finally:
                    os.close(secondary)
                    os.close(primary)
                self.assertEqual(result.returncode, returncode, result.stderr)
                # Before the confirmation, the script reminds the operator
                # that the contact account needs quota update permission.
                self.assertIn(
                    "Note: team@example.com must be a Google account with "
                    "cloudquotas.quotas.update on every project",
                    result.stderr,
                )
        self.assertEqual(
            result.stdout.splitlines()[-1],
            "Processed 1 quota preference request(s).",
        )
        lookup, rejected_lookup, submitted = calls.read_text().splitlines()
        # Both runs look up existing preferences, and only the confirmed run
        # submits.
        self.assertEqual(lookup, rejected_lookup)
        self.assertEqual(
            lookup,
            "quotas preferences list --project=example-project "
            '--filter=service="compute.googleapis.com" AND '
            'quotaId="HDB-TOTAL-GB-per-project-region" AND '
            'dimensions.region="us-central1" '
            "--format=value(name.basename()) --limit=1",
        )
        self.assertIn(
            "quotas preferences update hd-preflight-hdb-total-gb-us-central1 ",
            submitted,
        )
        self.assertIn(" --allow-missing ", submitted)
        self.assertNotIn("--validate-only", submitted)
        self.assertNotIn("alpha", submitted)

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    def test_script_validate_only_needs_no_confirmation(self) -> None:
        script = self.render(nodes=10)[QIR_SCRIPT_NAME]
        env, calls = self.fake_gcloud_env()
        result = subprocess.run(
            ["bash", str(script), "--validate-only"],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines()[-1],
            "Validation passed: the script submitted no quota preferences. "
            "Google Cloud can still partially approve or deny valid requests.",
        )
        lookup, validated = calls.read_text().splitlines()
        self.assertTrue(lookup.startswith("quotas preferences list "))
        self.assertIn(" --allow-missing ", validated)
        self.assertTrue(validated.endswith("--validate-only"))

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    def test_script_updates_an_existing_preference(self) -> None:
        script = self.render(nodes=10)[QIR_SCRIPT_NAME]
        env, calls = self.fake_gcloud_env(existing_preference="console-pref")
        result = subprocess.run(
            ["bash", str(script), "--validate-only"],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "Updating existing preference console-pref for "
            "HDB-TOTAL-GB-per-project-region in example-project/us-central1.",
            result.stderr,
        )
        self.assertIn("   preference_id=console-pref\n", result.stdout)
        _, validated = calls.read_text().splitlines()
        self.assertTrue(
            validated.startswith("quotas preferences update console-pref ")
        )

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    def test_script_requires_a_contact_email(self) -> None:
        script = self.render(nodes=10, contact_email="")[QIR_SCRIPT_NAME]
        env, calls = self.fake_gcloud_env()
        refusal = (
            "Refusing: no contact email. Set contactEmail in the plan or "
            "QIR_CONTACT_EMAIL. The script submitted no quota preferences.\n"
        )
        result = subprocess.run(
            ["bash", str(script), "--validate-only"],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        self.assertEqual((result.returncode, result.stderr), (1, refusal))
        self.assertFalse(calls.exists())
        # A dry run only warns, and the printed commands omit --email.
        dry_run = self.run_script(script, "--dry-run")
        self.assertEqual(dry_run.returncode, 0, dry_run.stderr)
        self.assertEqual(
            dry_run.stderr,
            "Warning: no contact email. Validation and submission require "
            "one.\n",
        )
        self.assertNotIn("--email", dry_run.stdout)
        # QIR_CONTACT_EMAIL supplies the missing plan value.
        overridden = subprocess.run(
            ["bash", str(script), "--validate-only"],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env={**env, "QIR_CONTACT_EMAIL": "owner@example.com"},
        )
        self.assertEqual(overridden.returncode, 0, overridden.stderr)
        self.assertIn("--email=owner@example.com", calls.read_text())

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    def test_script_reports_failed_requests(self) -> None:
        script = self.render(nodes=10)[QIR_SCRIPT_NAME]
        env, _ = self.fake_gcloud_env(exit_code=1)
        result = subprocess.run(
            ["bash", str(script), "--validate-only"],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            result.stderr,
            "Note: team@example.com must be a Google account with "
            "cloudquotas.quotas.update on every project, not an unprivileged "
            "mailing alias. Otherwise, Cloud Quotas denies requests that need "
            "follow-up information.\n"
            "Warning: cannot list the quota preferences of example-project. "
            "Using preference ID hd-preflight-hdb-total-gb-us-central1.\n"
            "Failed preference IDs: hd-preflight-hdb-total-gb-us-central1\n"
            "Fix the errors above and rerun the script. Reruns update the "
            "existing preferences.\n",
        )

    @unittest.skipUnless(shutil.which("bash"), "bash is not installed")
    def test_script_without_requests_and_injection_safety(self) -> None:
        marker = pathlib.Path(self.temp_dir.name) / "injected"
        paths = self.render(nodes=1, plan_name=f"evil $(touch {marker})")
        result = self.run_script(paths[QIR_SCRIPT_NAME], "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No quota increase requests to submit.", result.stdout)
        injected = self.render(
            nodes=10, plan_name=f"evil $(touch {marker}) `touch {marker}`"
        )
        result = self.run_script(injected[QIR_SCRIPT_NAME], "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
