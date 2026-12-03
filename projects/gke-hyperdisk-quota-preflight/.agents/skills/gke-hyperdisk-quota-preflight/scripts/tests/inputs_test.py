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

"""Tests of plan and manifest file loading."""

import json
import pathlib
import tempfile
import unittest
from collections.abc import Iterable, Mapping
from typing import Any
from unittest import mock

from preflight import inputs
from preflight.inputs import (
    InputBudget,
    load_documents,
    load_manifests,
    load_plan_bundle,
    read_input_text,
)
from preflight.models import PreflightError

from .helpers import compute_class, plan_dict, rung, storage_class
from .yaml_fixtures import dump_yaml, dump_yaml_documents


class ManifestLoadingTest(unittest.TestCase):
    """Tests of manifest and plan loading from files and directories."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp_dir.name)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write(
        self, name: str, documents: Iterable[Mapping[str, Any]]
    ) -> pathlib.Path:
        """Writes YAML documents to a file under the temporary root."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump_yaml_documents(documents), encoding="utf-8")
        return path

    def test_kubectl_list_output_is_flattened(self) -> None:
        path = self.write(
            "discovered.yaml",
            [
                {
                    "apiVersion": "v1",
                    "kind": "List",
                    "items": [
                        compute_class("cc", rung("n4")),
                        storage_class("sc"),
                    ],
                }
            ],
        )
        kinds = [obj["kind"] for obj in load_manifests([path])]
        self.assertEqual(kinds, ["ComputeClass", "StorageClass"])

    def test_directories_are_scanned_recursively(self) -> None:
        self.write("a/one.yaml", [storage_class("one")])
        (self.root / "b").mkdir()
        (self.root / "b" / "two.json").write_text(
            json.dumps(storage_class("two")), encoding="utf-8"
        )
        (self.root / "notes.txt").write_text("ignored", encoding="utf-8")
        names = [obj["metadata"]["name"] for obj in load_manifests([self.root])]
        self.assertEqual(names, ["one", "two"])

    def test_plan_bundle_and_errors(self) -> None:
        bundle = self.write(
            "bundle.yaml", [{"scaleOutPlan": plan_dict()}, storage_class("sc")]
        )
        raw_plan, manifests = load_plan_bundle(bundle)
        self.assertEqual(raw_plan["name"], "test-plan")
        self.assertEqual(len(manifests), 1)
        no_plan = self.write("none.yaml", [storage_class("sc")])
        two = self.write(
            "two.yaml", [{"scaleOutPlan": {}}, {"scaleOutPlan": {}}]
        )
        broken = self.root / "broken.yaml"
        broken.write_text("key: [unclosed", encoding="utf-8")
        for path in (no_plan, two, broken, self.root / "missing.yaml"):
            with (
                self.subTest(path=path.name),
                self.assertRaises(PreflightError),
            ):
                load_plan_bundle(path)
        with self.assertRaises(PreflightError):
            load_manifests([self.root / "missing"])

    def test_non_utf8_files_and_json_null(self) -> None:
        utf16 = self.root / "utf16.yaml"
        utf16.write_text(dump_yaml(storage_class("sc")), encoding="utf-16")
        with self.assertRaises(PreflightError):
            load_manifests([utf16])
        empty = self.root / "empty.json"
        empty.write_text("null", encoding="utf-8")
        self.assertEqual(load_manifests([empty]), [])

    def test_rejects_yaml_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = pathlib.Path(temp_dir) / "alias.yaml"
            path.write_text("a: &x [1, 2]\nb: [*x, *x]\n", encoding="utf-8")
            with self.assertRaises(PreflightError) as caught:
                load_documents(path)
            self.assertIn("aliases are not supported", str(caught.exception))

    def test_input_that_grows_past_the_limit_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = pathlib.Path(temp_dir) / "plan.yaml"
            path.write_text("a: 1\n" * 10, encoding="utf-8")
            with mock.patch.object(inputs, "MAX_INPUT_FILE_BYTES", 50):
                self.assertEqual(read_input_text(path), "a: 1\n" * 10)
            with (
                mock.patch.object(
                    pathlib.Path,
                    "stat",
                    return_value=mock.Mock(st_size=1, st_mode=0o100644),
                ),
                mock.patch.object(inputs, "MAX_INPUT_FILE_BYTES", 20),
                self.assertRaises(PreflightError) as caught,
            ):
                read_input_text(path)
            self.assertIn("exceeds the input file limit", str(caught.exception))

    def test_total_input_limit_across_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = pathlib.Path(temp_dir)
            for index in range(3):
                (directory / f"sc-{index}.yaml").write_text(
                    dump_yaml(
                        {
                            "apiVersion": "storage.k8s.io/v1",
                            "kind": "StorageClass",
                            "metadata": {"name": f"sc-{index}"},
                            "provisioner": "pd.csi.storage.gke.io",
                        }
                    ),
                    encoding="utf-8",
                )
            size = (directory / "sc-0.yaml").stat().st_size
            with mock.patch.object(inputs, "MAX_TOTAL_INPUT_BYTES", size * 3):
                budget = InputBudget()
                objects = load_manifests([directory], budget)
                self.assertEqual(len(objects), 3)
                self.assertEqual(budget.used, size * 3)
            with (
                mock.patch.object(
                    inputs, "MAX_TOTAL_INPUT_BYTES", size * 3 - 1
                ),
                self.assertRaises(PreflightError) as caught,
            ):
                load_manifests([directory], InputBudget())
            self.assertIn("sc-2.yaml", str(caught.exception))
            self.assertIn("total input limit", str(caught.exception))
            self.assertEqual(len(load_manifests([directory])), 3)


if __name__ == "__main__":
    unittest.main()
