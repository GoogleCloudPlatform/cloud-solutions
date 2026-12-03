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

"""YAML serialization of test fixtures.

The module keeps the PyYAML dependency of the tests in one place.
"""

from collections.abc import Iterable
from typing import Any

import yaml


def dump_yaml(document: Any) -> str:
    """Returns one document as YAML text.

    Args:
        document: JSON-compatible document.

    Returns:
        The YAML text.
    """
    return yaml.safe_dump(document)


def dump_yaml_documents(documents: Iterable[Any]) -> str:
    """Returns several documents as one YAML stream.

    Args:
        documents: JSON-compatible documents.

    Returns:
        The YAML text, with a document separator between documents.
    """
    return yaml.safe_dump_all(documents)
