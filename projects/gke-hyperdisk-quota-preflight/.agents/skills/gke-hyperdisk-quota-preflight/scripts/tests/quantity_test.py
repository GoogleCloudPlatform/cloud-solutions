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

"""Tests of Kubernetes quantity and performance parsing."""

import unittest

from preflight.models import PreflightError
from preflight.values import parse_iops, parse_throughput_mibps, quantity_to_gib


class QuantityParsingTest(unittest.TestCase):
    """Tests of Kubernetes quantity, IOPS, and throughput parsing."""

    def test_storage_quantities_round_up_to_gib(self) -> None:
        cases = {
            "50Gi": 50,
            "1Ti": 1024,
            # Decimal suffixes use powers of 1,000: 100G is 93.1 GiB.
            "100G": 94,
            "1.5Ti": 1536,
            "500Gi": 500,
            "500G": 466,
            "1T": 932,
            "500Mi": 1,
            1073741824: 1,
            # Positive decimal exponents: 10e9 bytes is 9.3 GiB.
            "10e9": 10,
            "1e10": 10,
            "1.5E+12": 1397,
            "1e3": 1,
            # A bare E suffix means exa.
            "1E": 931322575,
        }
        for quantity, expected in cases.items():
            with self.subTest(quantity=quantity):
                self.assertEqual(quantity_to_gib(quantity, "test"), expected)

    def test_invalid_quantities_raise(self) -> None:
        for quantity in ("ten", "0Gi", "5Xi", "-1Gi", "1e-3", "1e", "1e1000"):
            with (
                self.subTest(quantity=quantity),
                self.assertRaises(PreflightError),
            ):
                quantity_to_gib(quantity, "test")
        with self.assertRaises(PreflightError) as caught:
            quantity_to_gib("1e19", "test")
        self.assertEqual(
            str(caught.exception),
            "test must be at most 9,223,372,036,854,775,807.",
        )

    def test_throughput_and_iops_parameters(self) -> None:
        self.assertEqual(parse_throughput_mibps("200Mi", "t"), 200)
        self.assertEqual(parse_throughput_mibps("300", "t"), 300)
        self.assertEqual(parse_throughput_mibps("1Gi", "t"), 1024)
        self.assertIsNone(parse_throughput_mibps(None, "t"))
        self.assertIsNone(parse_throughput_mibps("", "t"))
        self.assertEqual(parse_iops("3600", "t"), 3600)
        self.assertIsNone(parse_iops(None, "t"))
        # Superscript two is a Unicode digit that int() rejects.
        for value in ("3.5k", "\u00b2", "1\u00b2"):
            with (
                self.subTest(value=value),
                self.assertRaises(PreflightError),
            ):
                parse_iops(value, "t")
        # Only storage sizes accept an exponent, because a plain throughput
        # number means MiB/s.
        for value in ("\u00b2", "3e2"):
            with (
                self.subTest(value=value),
                self.assertRaises(PreflightError),
            ):
                parse_throughput_mibps(value, "t")


if __name__ == "__main__":
    unittest.main()
