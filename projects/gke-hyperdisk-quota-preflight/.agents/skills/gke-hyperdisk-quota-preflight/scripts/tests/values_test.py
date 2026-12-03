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

"""Tests of string coercion and quota value formatting."""

import unittest
from collections.abc import Callable

from preflight.models import PreflightError
from preflight.values import (
    MAX_INPUT_INTEGER,
    as_int,
    as_str,
    checked_quota_value,
    format_number,
    parse_iops,
    parse_quantity,
    parse_throughput_mibps,
    printable,
    report_text,
)


class ValueFormattingTest(unittest.TestCase):
    """Tests of value coercion, bounds, and formatting."""

    def test_as_str_strips_and_rejects_non_strings(self) -> None:
        self.assertEqual(as_str("  example-plan\n", "t"), "example-plan")
        self.assertEqual(as_str(None, "t"), "")
        for value in (3, True, ["a"]):
            with (
                self.subTest(value=value),
                self.assertRaises(PreflightError) as caught,
            ):
                as_str(value, "scaleOutPlan.name")
            self.assertEqual(
                str(caught.exception), "scaleOutPlan.name must be a string."
            )

    def test_format_number(self) -> None:
        self.assertEqual(format_number(None), "not reported")
        self.assertEqual(format_number(-1.0), "unlimited")
        self.assertEqual(format_number(81920.0), "81,920")
        self.assertEqual(format_number(1234.56), "1,234.6")

    def test_numbers_above_the_64_bit_range_are_rejected(self) -> None:
        too_large = str(MAX_INPUT_INTEGER + 1)
        calls: dict[str, Callable[[], object]] = {
            "integer": lambda: as_int(MAX_INPUT_INTEGER + 1, "t"),
            "whole float": lambda: as_int(1e300, "t"),
            # 8 EiB is 2**63 bytes.
            "quantity": lambda: parse_quantity("8Ei", "t"),
            "iops": lambda: parse_iops(too_large, "t"),
            # int() rejects more than 4,300 digits with a ValueError.
            "long iops": lambda: parse_iops("9" * 5000, "t"),
            "long throughput": lambda: parse_throughput_mibps("9" * 5000, "t"),
        }
        for case, call in calls.items():
            with (
                self.subTest(case=case),
                self.assertRaises(PreflightError) as caught,
            ):
                call()
            self.assertEqual(
                str(caught.exception),
                "t must be at most 9,223,372,036,854,775,807.",
            )
        largest = str(MAX_INPUT_INTEGER)
        self.assertEqual(as_int(MAX_INPUT_INTEGER, "t"), MAX_INPUT_INTEGER)
        self.assertEqual(parse_iops(largest, "t"), MAX_INPUT_INTEGER)
        self.assertEqual(
            parse_throughput_mibps(largest, "t"), MAX_INPUT_INTEGER
        )
        self.assertEqual(parse_throughput_mibps("250", "t"), 250)
        self.assertEqual(parse_throughput_mibps("1Gi", "t"), 1024)
        # gcloud compute regions describe reports some unrelated quota limits
        # above the 64-bit range, so quota values have no upper bound.
        self.assertEqual(checked_quota_value(1.9e19, "t", True), 1.9e19)

    def test_report_text_drops_markup_and_control_characters(self) -> None:
        safe = "n4-standard-8 (pool_a, pool.b): x/y"
        self.assertEqual(report_text(safe), safe)
        self.assertEqual(
            report_text("n4\x1b[31m <img src=x>\n[a](https://e.example) |`*#"),
            "n4??31m ?img src?x? ?a?(https://e.example) ????",
        )
        self.assertEqual(report_text("a\u202eb"), "a?b")
        self.assertEqual(report_text("<" * 101), "?" * 100 + "...")

    def test_printable_escapes_all_but_newlines(self) -> None:
        self.assertEqual(
            printable("a\x1b[2Jb\tc\u202ed\n\u00e9"),
            "a\\x1b[2Jb\\tc\\u202ed\n\u00e9",
        )


if __name__ == "__main__":
    unittest.main()
