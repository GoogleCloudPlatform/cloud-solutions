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

"""Safe YAML parsing that rejects aliases.

The module keeps the PyYAML dependency in one place. The rest of the package
calls load_yaml_documents and catches YamlError.
"""

from __future__ import annotations

from typing import Any

import yaml

# Base class of the errors that PyYAML raises for malformed YAML.
YamlError = yaml.YAMLError


class NoAliasSafeLoader(yaml.SafeLoader):
    """YAML safe loader that rejects aliases.

    Aliases let a small file describe a very large document. Kubernetes
    exports and scale-out plans do not need them. Anchors without aliases
    still parse, because they cannot expand the document.
    """

    def compose_node(self, parent: Any, index: Any) -> Any:
        """Composes a node and rejects alias references.

        Args:
            parent: Parent node.
            index: Index or key of the node in the parent.

        Returns:
            The composed node.

        Raises:
            yaml.composer.ComposerError: If the node is an alias.
        """
        # Check before composing: for an alias, the base class returns the
        # already composed anchored node, so later checks cannot detect it.
        if self.check_event(yaml.AliasEvent):
            raise yaml.composer.ComposerError(
                None,
                None,
                "YAML aliases are not supported",
                self.get_mark(),
            )
        return super().compose_node(parent, index)


def load_yaml_documents(text: str) -> list[Any]:
    """Parses every document of a YAML stream.

    Args:
        text: YAML text.

    Returns:
        The non-empty documents, in stream order.

    Raises:
        YamlError: If the text is not valid YAML or uses an alias.
    """
    return [
        document
        for document in yaml.load_all(text, Loader=NoAliasSafeLoader)
        if document is not None
    ]
