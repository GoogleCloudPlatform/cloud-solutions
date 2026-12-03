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

"""Tests of safe YAML parsing."""

import unittest

from preflight.yaml_safe import YamlError, load_yaml_documents


class LoadYamlDocumentsTest(unittest.TestCase):
    """Tests of load_yaml_documents."""

    def test_returns_non_empty_documents_in_order(self) -> None:
        text = "a: 1\n---\n---\nb: [2, 3]\n...\n"
        self.assertEqual(load_yaml_documents(text), [{"a": 1}, {"b": [2, 3]}])

    def test_empty_stream_has_no_documents(self) -> None:
        for text in ("", "\n", "---\n", "# only a comment\n"):
            with self.subTest(text=text):
                self.assertEqual(load_yaml_documents(text), [])

    def test_aliases_are_rejected_with_their_location(self) -> None:
        with self.assertRaises(YamlError) as caught:
            load_yaml_documents("a: &x [1, 2]\nb: *x\n")
        message = str(caught.exception)
        self.assertIn("YAML aliases are not supported", message)
        self.assertIn("line 2", message)

    def test_anchor_without_alias_is_accepted(self) -> None:
        self.assertEqual(load_yaml_documents("a: &x 1\n"), [{"a": 1}])

    def test_malformed_yaml_raises_yaml_error(self) -> None:
        for text in ("a: [1, 2\n", "a: b: c\n", "\tkey: value\n"):
            with self.subTest(text=text), self.assertRaises(YamlError):
                load_yaml_documents(text)

    def test_python_tags_are_not_constructed(self) -> None:
        with self.assertRaises(YamlError):
            load_yaml_documents("!!python/object/apply:os.system ['true']\n")


if __name__ == "__main__":
    unittest.main()
