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

"""Tests of the validator registry."""

import unittest
from unittest import mock

from preflight import registry
from preflight.models import Finding, Severity, ValidatorResult
from preflight.registry import (
    PreflightContext,
    overall_status,
    register_validator,
    run_validators,
)
from preflight.validators import VALIDATORS

from .helpers import (
    compute_class,
    make_context,
    plan_dict,
    region_document,
    rung,
)


class ValidatorRegistryTest(unittest.TestCase):
    """Tests of validator registration and execution order."""

    def test_registry_order_and_titles(self) -> None:
        title = (
            "Regional Hyperdisk Balanced quota ceiling (80 TiB common limit)"
        )
        self.assertEqual(
            [(v.name, v.title) for v in VALIDATORS],
            [
                ("check_regional_hyperdisk_80tib_ceiling", title),
            ],
        )

    def test_new_validators_plug_in_without_changes(self) -> None:
        context = make_context(
            [compute_class("cc", rung("n4"))],
            plan_dict([("cc", 1)]),
            [region_document(("HDB_TOTAL_GB", 81920.0, 0.0))],
        )
        with mock.patch.object(registry, "VALIDATORS", []):

            @register_validator("Example")
            def check_example(_context: PreflightContext) -> ValidatorResult:
                """Returns one WARN finding for the plug-in test."""
                return ValidatorResult(
                    findings=[Finding("EXAMPLE", Severity.WARN, "s", "m")]
                )

            outcomes = run_validators(context)
        self.assertEqual(outcomes[0].validator.name, check_example.__name__)
        self.assertEqual(outcomes[0].status, Severity.WARN)
        self.assertEqual(overall_status(outcomes), Severity.WARN)

    def test_duplicate_validator_names_are_rejected(self) -> None:
        def check_twice(_context: PreflightContext) -> ValidatorResult:
            """Returns an empty result for the duplicate registration test."""
            return ValidatorResult()

        with mock.patch.object(registry, "VALIDATORS", []):
            register_validator("First")(check_twice)
            with self.assertRaisesRegex(
                ValueError,
                "^A validator named check_twice is already registered.$",
            ):
                register_validator("Second")(check_twice)
            self.assertEqual(len(registry.VALIDATORS), 1)


if __name__ == "__main__":
    unittest.main()
