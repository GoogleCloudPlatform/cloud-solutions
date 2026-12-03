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

"""Integration tests of the hyperdisk_preflight.py script and package layout."""

import ast
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

from preflight.models import EXIT_ERROR, EXIT_FAIL, EXIT_PASS
from preflight.outputs import REPORT_JSON_NAME

from .helpers import OFFLINE_SNAPSHOT, SCENARIO_DIR, SCRIPT_DIR

ENTRY_POINT = SCRIPT_DIR / "hyperdisk_preflight.py"
PACKAGE_DIR = SCRIPT_DIR / "preflight"


def run_entry_point(*args: str) -> subprocess.CompletedProcess[str]:
    """Runs hyperdisk_preflight.py in a new interpreter from another directory.

    Args:
        *args: Command-line arguments of the script.

    Returns:
        The completed process with text output.
    """
    return subprocess.run(
        [sys.executable, str(ENTRY_POINT), *args],
        check=False,
        capture_output=True,
        text=True,
        cwd=pathlib.Path(tempfile.gettempdir()),
        timeout=120,
    )


class EntryPointTest(unittest.TestCase):
    """Tests that the documented script path runs the CLI."""

    def test_help_lists_the_documented_options(self) -> None:
        result = run_entry_point("--help")
        self.assertEqual(result.returncode, EXIT_PASS, result.stderr)
        for option in ("--plan", "--manifests", "--live", "--output-dir"):
            self.assertIn(option, result.stdout)

    @unittest.skipUnless(SCENARIO_DIR.is_dir(), "scenarios not found")
    def test_scenario_exit_codes_and_report(self) -> None:
        cases = {
            "pass-small-scaleout.yaml": EXIT_PASS,
            "fail-80tib-breach.yaml": EXIT_FAIL,
        }
        for scenario, expected in cases.items():
            with (
                self.subTest(scenario=scenario),
                tempfile.TemporaryDirectory() as output_dir,
            ):
                result = run_entry_point(
                    "--plan",
                    str(SCENARIO_DIR / scenario),
                    "--quota-snapshot-json",
                    str(OFFLINE_SNAPSHOT),
                    "--output-dir",
                    output_dir,
                    "--log-level",
                    "ERROR",
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                report = json.loads(
                    (pathlib.Path(output_dir) / REPORT_JSON_NAME).read_text(
                        encoding="utf-8"
                    )
                )
                self.assertEqual(
                    [v["name"] for v in report["validators"]],
                    ["check_regional_hyperdisk_80tib_ceiling"],
                )

    def test_invalid_input_exits_with_the_error_code(self) -> None:
        with tempfile.TemporaryDirectory() as output_dir:
            result = run_entry_point(
                "--plan",
                str(pathlib.Path(output_dir) / "missing.yaml"),
                "--quota-snapshot-json",
                str(pathlib.Path(output_dir) / "missing.json"),
                "--output-dir",
                output_dir,
            )
        self.assertEqual(result.returncode, EXIT_ERROR)
        self.assertIn("does not exist", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class PackageLayoutTest(unittest.TestCase):
    """Tests that every module imports on its own, without import cycles."""

    def test_every_module_imports_in_a_new_interpreter(self) -> None:
        modules = sorted(
            ".".join(path.relative_to(SCRIPT_DIR).with_suffix("").parts)
            for path in PACKAGE_DIR.rglob("*.py")
            if "__pycache__" not in path.parts
        )
        expected = {"preflight.cli", "preflight.validators.capacity"}
        self.assertEqual(expected - set(modules), set())
        for module in modules:
            name = module.removesuffix(".__init__")
            with self.subTest(module=name):
                result = subprocess.run(
                    [sys.executable, "-c", f"import {name}"],
                    check=False,
                    capture_output=True,
                    text=True,
                    cwd=SCRIPT_DIR,
                    timeout=60,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_sources_use_python_3_11_syntax(self) -> None:
        # The documented minimum is Python 3.11, while the test image runs a
        # newer release, so parse every module with the 3.11 grammar.
        sources = [ENTRY_POINT, *PACKAGE_DIR.rglob("*.py")]
        for path in sources:
            with self.subTest(path=path.name):
                ast.parse(
                    path.read_text(encoding="utf-8"),
                    filename=str(path),
                    feature_version=(3, 11),
                )


if __name__ == "__main__":
    unittest.main()
