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

"""Bounded, alias-free loading of plan, manifest, and snapshot files."""

from __future__ import annotations

import dataclasses
import json
import logging
import pathlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from preflight.models import MIB_BYTES, PreflightError
from preflight.values import as_mapping, excerpt
from preflight.yaml_safe import YamlError, load_yaml_documents

LOGGER = logging.getLogger(__name__)

# Largest plan, manifest, or quota snapshot file that the CLI reads.
MAX_INPUT_FILE_BYTES = 32 * MIB_BYTES
# Largest combined size of all plan, manifest, and snapshot files in a run.
MAX_TOTAL_INPUT_BYTES = 4 * MAX_INPUT_FILE_BYTES

MANIFEST_SUFFIXES = frozenset({".json", ".yaml", ".yml"})


@dataclasses.dataclass
class InputBudget:
    """Running total of the input bytes that one CLI run reads.

    Attributes:
        used: Bytes read so far.
    """

    used: int = 0

    def consume(self, path: pathlib.Path, size: int) -> None:
        """Adds size bytes to the total.

        Args:
            path: File that the bytes come from.
            size: Size of the file in bytes.

        Raises:
            PreflightError: If the total exceeds MAX_TOTAL_INPUT_BYTES.
        """
        if self.used + size > MAX_TOTAL_INPUT_BYTES:
            raise PreflightError(
                f"Reading {path} exceeds the total input limit of "
                f"{MAX_TOTAL_INPUT_BYTES // MIB_BYTES} MiB across all "
                "input files. Export only the namespaces and objects "
                "that the scale-out changes."
            )
        self.used += size


def file_too_large_error(path: pathlib.Path) -> PreflightError:
    """Returns the error for an input file above MAX_INPUT_FILE_BYTES.

    Args:
        path: Oversized input file.

    Returns:
        The error to raise.
    """
    return PreflightError(
        f"{path} exceeds the input file limit of "
        f"{MAX_INPUT_FILE_BYTES // MIB_BYTES} MiB. Split the content into "
        "smaller files."
    )


def read_input_text(
    path: pathlib.Path, budget: InputBudget | None = None
) -> str:
    """Reads a plan, manifest, or quota snapshot file as UTF-8 text.

    Args:
        path: Input file.
        budget: Running total of the input bytes of the run, if any.

    Returns:
        The file content.

    Raises:
        PreflightError: If the path does not exist, is not a regular file, is
            larger than MAX_INPUT_FILE_BYTES, exceeds the total input
            limit, or is not UTF-8 text.
    """
    try:
        if not path.exists():
            raise PreflightError(f"{path} does not exist.")
        if not path.is_file():
            raise PreflightError(f"{path} is not a regular file.")
        # Check the size before reading so that an oversized file fails
        # without loading it into memory.
        if path.stat().st_size > MAX_INPUT_FILE_BYTES:
            raise file_too_large_error(path)
        # Read one byte past the limit in case the file grew after stat.
        with path.open("rb") as stream:
            data = stream.read(MAX_INPUT_FILE_BYTES + 1)
        if len(data) > MAX_INPUT_FILE_BYTES:
            raise file_too_large_error(path)
        if budget is not None:
            budget.consume(path, len(data))
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise PreflightError(
            f"Cannot read {path} as UTF-8 text: {error}"
        ) from error


def load_documents(
    path: pathlib.Path, budget: InputBudget | None = None
) -> list[Any]:
    """Loads all JSON or YAML documents from a file.

    Args:
        path: File to read.
        budget: Running total of the input bytes of the run, if any.

    Returns:
        The non-empty documents of the file.

    Raises:
        PreflightError: If the CLI cannot read or parse the file.
    """
    text = read_input_text(path, budget)
    try:
        if path.suffix == ".json":
            document = json.loads(text)
            return [] if document is None else [document]
        return load_yaml_documents(text)
    except (json.JSONDecodeError, YamlError) as error:
        raise PreflightError(f"Cannot parse {path}: {error}") from error
    # PyYAML raises these instead of a YAMLError for invalid values, such as
    # the timestamp 2026-13-45 or the tagged value !!bool maybe, and for
    # deeply nested input. The message repeats only an excerpt of the value.
    except (ValueError, KeyError, AttributeError, RecursionError) as error:
        raise PreflightError(
            f"Cannot parse {path}: {type(error).__name__}: {excerpt(error)}"
        ) from error


def flatten_objects(documents: Iterable[Any]) -> Iterator[Mapping[str, Any]]:
    """Yields Kubernetes objects, expanding kubectl List documents.

    Args:
        documents: Parsed documents.

    Yields:
        Mappings that have a kind field.
    """
    for document in documents:
        if not isinstance(document, Mapping) or "kind" not in document:
            continue
        items = document.get("items")
        if str(document["kind"]).endswith("List") and isinstance(items, list):
            yield from flatten_objects(items)
        else:
            yield document


def load_manifests(
    paths: Sequence[pathlib.Path], budget: InputBudget | None = None
) -> list[Mapping[str, Any]]:
    """Loads Kubernetes objects from files and directories.

    Args:
        paths: Manifest files, or directories to scan recursively.
        budget: Running total of the input bytes of the run, if any.

    Returns:
        The Kubernetes objects in path order.

    Raises:
        PreflightError: If a path does not exist or the CLI cannot parse
            it.
    """
    objects: list[Mapping[str, Any]] = []
    for path in paths:
        if path.is_dir():
            # Sort the directory listing so that the load order, and therefore
            # which duplicate definition wins, does not depend on the file
            # system.
            files = sorted(
                item
                for item in path.rglob("*")
                if item.is_file() and item.suffix in MANIFEST_SUFFIXES
            )
        elif path.is_file():
            files = [path]
        else:
            raise PreflightError(f"Manifest path does not exist: {path}")
        for file_path in files:
            file_objects = list(
                flatten_objects(load_documents(file_path, budget))
            )
            LOGGER.debug(
                "Loaded %d Kubernetes objects from %s",
                len(file_objects),
                file_path,
            )
            objects.extend(file_objects)
    return objects


def load_plan_bundle(
    path: pathlib.Path,
    budget: InputBudget | None = None,
) -> tuple[Mapping[str, Any], list[Mapping[str, Any]]]:
    """Loads a scale-out plan and any manifests embedded in the same file.

    Args:
        path: JSON or YAML file that contains one scaleOutPlan document.
        budget: Running total of the input bytes of the run, if any.

    Returns:
        A tuple of the raw plan and the embedded Kubernetes objects.

    Raises:
        PreflightError: If the file does not contain exactly one plan.
    """
    documents = load_documents(path, budget)
    plans = [
        doc
        for doc in documents
        if isinstance(doc, Mapping) and "scaleOutPlan" in doc
    ]
    # Reject several plans instead of picking one, so that the run
    # does not silently ignore part of the input.
    if len(plans) != 1:
        raise PreflightError(
            f"{path} must contain exactly one document with a top-level "
            "scaleOutPlan key."
        )
    raw_plan = as_mapping(plans[0]["scaleOutPlan"], "scaleOutPlan")
    manifests = list(
        flatten_objects(doc for doc in documents if doc is not plans[0])
    )
    return raw_plan, manifests
