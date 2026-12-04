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

"""Coercion, validation, and formatting of untrusted input values."""

from __future__ import annotations

import decimal
import math
import re
from collections.abc import Mapping
from typing import Any

from preflight.models import (
    DEFAULT_NAMESPACE,
    MIB_BYTES,
    NAMESPACE_RULE,
    OBJECT_NAME_RULE,
    NameRule,
    PreflightError,
)

GIB_BYTES = 2**30

# Quota limit that Compute Engine reports for an unlimited quota.
UNLIMITED_QUOTA_LIMIT = -1.0

# Longest excerpt of a rejected input value that error messages repeat.
MAX_ERROR_EXCERPT_LENGTH = 40
# Longest manifest or snapshot text that reports repeat.
MAX_REPORT_TEXT_LENGTH = 100
# Kubernetes stores counts and sizes as signed 64-bit integers. Larger plan
# and manifest values cannot be real, and they overflow the float arithmetic
# of the quota checks.
MAX_INPUT_INTEGER = 2**63 - 1
# Characters other than these in manifest or snapshot text could add Markdown
# or HTML markup to reports, or terminal control sequences to logs.
UNSAFE_REPORT_CHARACTER = re.compile(r"[^\w .,:/()-]")

# Subset of the Kubernetes quantity syntax without negative signs or negative
# exponents, so negative and fractional-byte values fail validation. The
# number accepts the 5, 5.5, 5., and .5 forms with an optional plus sign. A
# positive decimal exponent, such as 1e10, has at most three digits, because
# any larger exponent exceeds MAX_INPUT_INTEGER for a nonzero number. A bare E
# suffix means exa, as in Kubernetes.
QUANTITY_PATTERN = re.compile(
    r"^\+?([0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
    r"(?:([KMGTPE]i|[kMGTPEm])|[eE]\+?([0-9]{1,3}))?$"
)
# Decimal multipliers convert values such as 1.1Ti to bytes without
# binary floating-point rounding before the GiB round-up.
QUANTITY_MULTIPLIERS = {
    None: decimal.Decimal(1),
    "m": decimal.Decimal("0.001"),
    "k": decimal.Decimal(10**3),
    "M": decimal.Decimal(10**6),
    "G": decimal.Decimal(10**9),
    "T": decimal.Decimal(10**12),
    "P": decimal.Decimal(10**15),
    "E": decimal.Decimal(10**18),
    "Ki": decimal.Decimal(2**10),
    "Mi": decimal.Decimal(2**20),
    "Gi": decimal.Decimal(2**30),
    "Ti": decimal.Decimal(2**40),
    "Pi": decimal.Decimal(2**50),
    "Ei": decimal.Decimal(2**60),
}


def as_mapping(value: Any, context: str) -> Mapping[str, Any]:
    """Returns value as a mapping, treating None as an empty mapping.

    Args:
        value: Parsed YAML or JSON value.
        context: Location of the value for error messages.

    Returns:
        The mapping, or an empty dict when value is None.

    Raises:
        PreflightError: If value is neither None nor a mapping.
    """
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise PreflightError(f"{context} must be a mapping.")
    return value


def as_list(value: Any, context: str) -> list[Any]:
    """Returns value as a list, treating None as an empty list.

    Args:
        value: Parsed YAML or JSON value.
        context: Location of the value for error messages.

    Returns:
        The list, or an empty list when value is None.

    Raises:
        PreflightError: If value is neither None nor a list.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise PreflightError(f"{context} must be a list.")
    return value


def as_str(value: Any, context: str) -> str:
    """Returns value as a stripped string, treating None as empty.

    Args:
        value: Parsed YAML or JSON value.
        context: Location of the value for error messages.

    Returns:
        The stripped string.

    Raises:
        PreflightError: If value is neither None nor a string.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PreflightError(f"{context} must be a string.")
    return value.strip()


def excerpt(value: Any) -> str:
    """Returns a short, escaped excerpt of an untrusted value for messages.

    Args:
        value: Rejected input value.

    Returns:
        The repr of the value. The function truncates values longer than
        MAX_ERROR_EXCERPT_LENGTH characters to that length and appends an
        ellipsis.
    """
    text = str(value)
    if len(text) > MAX_ERROR_EXCERPT_LENGTH:
        text = text[:MAX_ERROR_EXCERPT_LENGTH] + "..."
    # repr escapes newlines and control characters, so untrusted text
    # cannot forge extra log or report lines.
    return repr(text)


def too_large_error(context: str) -> PreflightError:
    """Returns the error for a number above MAX_INPUT_INTEGER.

    Args:
        context: Location of the value for error messages.

    Returns:
        The error to raise.
    """
    return PreflightError(f"{context} must be at most {MAX_INPUT_INTEGER:,}.")


def kubernetes_name(
    value: Any, context: str, rule: NameRule = OBJECT_NAME_RULE
) -> str:
    """Returns a validated Kubernetes object name or namespace.

    Args:
        value: Parsed YAML or JSON value.
        context: Location of the value for error messages.
        rule: Syntax that the value must follow. Defaults to object names.

    Returns:
        The name, or an empty string when value is None or empty.

    Raises:
        PreflightError: If the value does not follow the rule. The message
            omits the value so that untrusted text does not reach reports or
            logs.
    """
    name = as_str(value, context)
    if not name:
        return ""
    if len(name) > rule.max_length or not rule.pattern.fullmatch(name):
        raise PreflightError(
            f"{context} must contain only {rule.allowed}, start and end with "
            f"a letter or digit, and have at most {rule.max_length} "
            "characters."
        )
    return name


def as_int(value: Any, context: str, minimum: int = 0) -> int:
    """Returns value as an integer that is at least minimum.

    YAML and JSON inputs must use unquoted integers, so the function rejects
    quoted numbers and booleans.

    Args:
        value: Parsed YAML or JSON value.
        context: Location of the value for error messages.
        minimum: Smallest accepted value.

    Returns:
        The integer.

    Raises:
        PreflightError: If value is not a whole number between minimum and
            MAX_INPUT_INTEGER.
    """
    # bool is a subclass of int, so reject True and False explicitly.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PreflightError(f"{context} must be an unquoted integer.")
    if isinstance(value, float) and not value.is_integer():
        raise PreflightError(f"{context} must be a whole number.")
    number = int(value)
    if number < minimum:
        raise PreflightError(f"{context} must be at least {minimum}.")
    if number > MAX_INPUT_INTEGER:
        raise too_large_error(context)
    return number


def as_number(value: Any, context: str) -> float:
    """Returns value as a float.

    Args:
        value: Parsed YAML or JSON value.
        context: Location of the value for error messages.

    Returns:
        The number.

    Raises:
        PreflightError: If value is not an unquoted number.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PreflightError(f"{context} must be an unquoted number.")
    return float(value)


def checked_quota_value(value: float, context: str, is_limit: bool) -> float:
    """Returns a quota limit or usage after a range check.

    Args:
        value: Quota limit or usage.
        context: Location of the value for error messages.
        is_limit: Whether value is a limit, which can be -1 for unlimited.

    Returns:
        The value.

    Raises:
        PreflightError: If value is not finite, or is negative and is
            not the unlimited limit.
    """
    # JSON and YAML parsers accept NaN and infinity, which break the
    # quota arithmetic and comparisons.
    if not math.isfinite(value):
        raise PreflightError(f"{context} must be a finite number.")
    if value < 0 and not (is_limit and value == UNLIMITED_QUOTA_LIMIT):
        allowed = "zero or more"
        if is_limit:
            allowed += ", or -1 for unlimited"
        raise PreflightError(f"{context} must be {allowed}.")
    return value


def parse_quantity(value: Any, context: str) -> decimal.Decimal:
    """Parses a Kubernetes resource quantity.

    Args:
        value: Quantity such as 50Gi, 1Ti, 100G, 3k, or 1e10.
        context: Location of the value for error messages.

    Returns:
        The quantity as a decimal number, in bytes for storage quantities.

    Raises:
        PreflightError: If the quantity uses an unsupported format or
            exceeds MAX_INPUT_INTEGER.
    """
    text = str(value).strip()
    match = QUANTITY_PATTERN.match(text)
    if match is None:
        raise PreflightError(
            f"{context} has an unsupported Kubernetes quantity: "
            f"{excerpt(text)}."
        )
    number, suffix, exponent = match.groups()
    # Building the exponent form from text keeps it exact without decimal
    # context arithmetic.
    quantity = (
        decimal.Decimal(f"{number}e{exponent}")
        if exponent
        else decimal.Decimal(number) * QUANTITY_MULTIPLIERS[suffix]
    )
    if quantity > MAX_INPUT_INTEGER:
        raise too_large_error(context)
    return quantity


def quantity_to_gib(value: Any, context: str) -> int:
    """Converts a storage quantity to whole GiB, rounding up.

    Compute Engine sizes disks in whole GiB, which quota reports as GB.

    Args:
        value: Kubernetes storage quantity.
        context: Location of the value for error messages.

    Returns:
        The size in GiB.

    Raises:
        PreflightError: If the quantity is invalid or not positive.
    """
    size_gib = math.ceil(parse_quantity(value, context) / GIB_BYTES)
    if size_gib <= 0:
        raise PreflightError(f"{context} must be a positive storage size.")
    return size_gib


def parse_iops(value: Any, context: str) -> int | None:
    """Parses a provisioned IOPS parameter.

    The PD CSI driver parses the value as a Kubernetes quantity, so 3k means
    3,000 IOPS.

    Args:
        value: Parameter value, or None.
        context: Location of the value for error messages.

    Returns:
        The IOPS value, or None when the parameter is not set.

    Raises:
        PreflightError: If the value is not a quantity of whole IOPS or
            exceeds MAX_INPUT_INTEGER.
    """
    text = str(value).strip() if value is not None else ""
    if not text:
        return None
    quantity = parse_quantity(text, context)
    if quantity != quantity.to_integral_value():
        raise PreflightError(f"{context} must be a whole number of IOPS.")
    return int(quantity)


def parse_throughput_mibps(value: Any, context: str) -> int | None:
    """Parses a provisioned throughput parameter such as 250Mi.

    The PD CSI driver parses the value as a quantity of bytes per second and
    rounds it up to whole MiB/s, so a plain number such as 250 means 250
    bytes per second, which Compute Engine rejects.

    Args:
        value: Parameter value, or None.
        context: Location of the value for error messages.

    Returns:
        The throughput in MiB/s, or None when the parameter is not set.

    Raises:
        PreflightError: If the value is not a valid quantity, has no unit, or
            exceeds MAX_INPUT_INTEGER.
    """
    text = str(value).strip() if value is not None else ""
    if not text:
        return None
    quantity = parse_quantity(text, context)
    # parse_quantity accepted the text, so the pattern matches. A quantity
    # without a suffix, such as 250 or 2.5e8, is bytes per second.
    match = QUANTITY_PATTERN.match(text)
    if match is not None and match.group(2) is None:
        raise PreflightError(
            f"{context} has no unit. The PD CSI driver reads a plain number "
            "as bytes per second, so use a Mi suffix, such as 250Mi."
        )
    return math.ceil(quantity / MIB_BYTES)


def format_number(value: float | None) -> str:
    """Formats a quota value for reports.

    Args:
        value: Value to format. None means not reported, and negative values
            mean unlimited quota.

    Returns:
        The formatted value.
    """
    if value is None:
        return "not reported"
    if value < 0:
        return "unlimited"
    if float(value).is_integer():
        return f"{int(value):,}"
    return f"{value:,.1f}"


def single_line(text: str) -> str:
    """Collapses all whitespace, including newlines, into single spaces.

    Args:
        text: Text for a script comment, a Markdown table cell, or a QIR
            justification.

    Returns:
        The text on one line.
    """
    return " ".join(str(text).split())


def report_text(value: Any) -> str:
    """Returns untrusted manifest or snapshot text bounded for reports.

    Args:
        value: Text from a manifest or a quota snapshot.

    Returns:
        The text on one line, with a question mark in place of each
        character other than letters, digits, underscores, spaces, and
        . , : / ( ) -. The function truncates text longer than
        MAX_REPORT_TEXT_LENGTH characters to that length and appends an
        ellipsis.
    """
    text = UNSAFE_REPORT_CHARACTER.sub("?", single_line(value))
    if len(text) > MAX_REPORT_TEXT_LENGTH:
        text = text[:MAX_REPORT_TEXT_LENGTH] + "..."
    return text


def printable(text: str) -> str:
    """Escapes the non-printable characters of a log message.

    Args:
        text: Log message, which can repeat file paths and command output.

    Returns:
        The text with each non-printable character other than a newline,
        such as the escape character of terminal control sequences, written
        as a Python escape sequence.
    """
    return "".join(
        (
            char
            if char.isprintable() or char == "\n"
            else char.encode("unicode_escape").decode("ascii")
        )
        for char in text
    )


def object_name(obj: Mapping[str, Any]) -> str:
    """Returns metadata.name of a Kubernetes object.

    Args:
        obj: Kubernetes object.

    Returns:
        The object name.

    Raises:
        PreflightError: If metadata.name is missing or is not a valid object
            name.
    """
    kind = obj.get("kind")
    metadata = as_mapping(obj.get("metadata"), f"{kind} metadata")
    name = kubernetes_name(metadata.get("name"), f"{kind} metadata.name")
    if not name:
        raise PreflightError(f"A {kind} object has no name.")
    return name


def object_namespace(obj: Mapping[str, Any]) -> str:
    """Returns metadata.namespace of a Kubernetes object or the default.

    Args:
        obj: Kubernetes object.

    Returns:
        The object namespace.

    Raises:
        PreflightError: If metadata has an invalid type or metadata.namespace
            is not a valid namespace.
    """
    kind = obj.get("kind")
    metadata = as_mapping(obj.get("metadata"), f"{kind} metadata")
    namespace = kubernetes_name(
        metadata.get("namespace"), f"{kind} metadata.namespace", NAMESPACE_RULE
    )
    return namespace or DEFAULT_NAMESPACE


def basename(value: Any) -> str:
    """Returns the last path segment of a Compute Engine resource URL.

    Args:
        value: Resource URL or name, or None.

    Returns:
        The last path segment, or an empty string when value is empty.
    """
    return str(value or "").rstrip("/").rsplit("/", 1)[-1]


def plain_number(value: float) -> str:
    """Formats a quota value without exponent notation or separators.

    Args:
        value: Quota value.

    Returns:
        The value as an integer string when it is whole, otherwise as a decimal
        string.
    """
    # str() writes large whole floats in exponent notation, such as
    # 1e+20, so convert whole values to int first.
    if float(value).is_integer():
        return str(int(value))
    return str(value)
