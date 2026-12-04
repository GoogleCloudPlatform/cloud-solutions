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

    def test_kubernetes_number_forms(self) -> None:
        # Kubernetes accepts a plus sign and the 5., .5, and 5.5 forms.
        cases = {"+5Gi": 5, ".5Gi": 1, "5.Gi": 5, "1.5Gi": 2, "+1e10": 10}
        for quantity, expected in cases.items():
            with self.subTest(quantity=quantity):
                self.assertEqual(quantity_to_gib(quantity, "test"), expected)

    def test_invalid_quantities_raise(self) -> None:
        for quantity in (
            "ten",
            "0Gi",
            "5Xi",
            "-1Gi",
            "1e-3",
            "1e",
            "1e1000",
            ".Gi",
            "++5Gi",
            "5.5.5Gi",
        ):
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

    def test_throughput_parameters(self) -> None:
        self.assertEqual(parse_throughput_mibps("200Mi", "t"), 200)
        self.assertEqual(parse_throughput_mibps("1Gi", "t"), 1024)
        # The driver rounds up to whole MiB/s: 250M bytes is 238.4 MiB.
        self.assertEqual(parse_throughput_mibps("250M", "t"), 239)
        self.assertEqual(parse_throughput_mibps("+188Mi", "t"), 188)
        self.assertIsNone(parse_throughput_mibps(None, "t"))
        self.assertIsNone(parse_throughput_mibps("", "t"))
        # The driver reads quantities without a suffix as bytes per second.
        for value in ("300", "+300", "2.5e8", "300."):
            with (
                self.subTest(value=value),
                self.assertRaises(PreflightError) as caught,
            ):
                parse_throughput_mibps(value, "t")
            self.assertEqual(
                str(caught.exception),
                "t has no unit. The PD CSI driver reads a plain number as "
                "bytes per second, so use a Mi suffix, such as 250Mi.",
            )
        # Superscript two is a Unicode digit that the pattern rejects.
        with self.assertRaises(PreflightError):
            parse_throughput_mibps("\u00b2Mi", "t")

    def test_iops_parameters(self) -> None:
        cases = {"3600": 3600, "3k": 3000, "3.5k": 3500, "1e4": 10000}
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(parse_iops(value, "t"), expected)
        self.assertIsNone(parse_iops(None, "t"))
        for value in ("1500m", "3.5", "\u00b2", "1\u00b2", "ten"):
            with (
                self.subTest(value=value),
                self.assertRaises(PreflightError),
            ):
                parse_iops(value, "t")
        with self.assertRaises(PreflightError) as caught:
            parse_iops("3.5", "t")
        self.assertEqual(
            str(caught.exception), "t must be a whole number of IOPS."
        )


if __name__ == "__main__":
    unittest.main()
