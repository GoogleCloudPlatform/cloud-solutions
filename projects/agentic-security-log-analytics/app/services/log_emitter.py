# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Structured JSON stdout logger with trace correlation and ring buffer."""

import collections
import datetime
import json
import os
import sys
import threading
import uuid
from typing import Any

_RING_LOCK = threading.Lock()
_RECENT_LOGS: collections.deque[dict[str, Any]] = collections.deque(maxlen=250)


def extract_trace_id(cloud_trace_header: str | None) -> str:
    """Extracts the 32-hex trace ID from X-Cloud-Trace-Context or generates."""
    if cloud_trace_header:
        candidate = cloud_trace_header.split("/", 1)[0].strip()
        if candidate:
            return candidate
    return uuid.uuid4().hex


def emit_security_event(
    *,
    event_type: str,
    severity: str = "INFO",
    trace_id: str | None = None,
    attack_category: str = "BENIGN",
    http_method: str | None = None,
    request_path: str | None = None,
    query_string: str | None = None,
    http_status: int | None = None,
    client_ip: str | None = None,
    geo_country: str | None = None,
    user_agent: str | None = None,
    session_user_id: int | None = None,
    target_user_id: int | None = None,
    resource_owner_id: int | None = None,
    is_cross_account_access: bool = False,
    target_order_id: int | None = None,
    sql_executed: str | None = None,
    row_count_returned: int | None = None,
    error_message: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Emits a Cloud Logging structured JSON entry and caches it in memory."""
    now = datetime.datetime.now(datetime.timezone.utc)
    resolved_trace = trace_id or uuid.uuid4().hex
    project_id = os.getenv("GCP_PROJECT_ID", "")

    entry: dict[str, Any] = {
        "event_timestamp": now.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "severity": severity,
        "event_type": event_type,
        "attack_category": attack_category,
        "trace_id": resolved_trace,
        "http_method": http_method,
        "request_path": request_path,
        "query_string": query_string,
        "http_status": http_status,
        "client_ip": client_ip,
        "geo_country": geo_country,
        "user_agent": user_agent,
        "session_user_id": session_user_id,
        "target_user_id": target_user_id,
        "resource_owner_id": resource_owner_id,
        "is_cross_account_access": is_cross_account_access,
        "target_order_id": target_order_id,
        "sql_executed": sql_executed,
        "row_count_returned": row_count_returned,
        "error_message": error_message,
    }
    if project_id:
        entry["logging.googleapis.com/trace"] = (
            f"projects/{project_id}/traces/{resolved_trace}"
        )
    if extra:
        entry.update(extra)

    # Remove None values so Cloud Logging jsonPayload stays compact.
    compact = {k: v for k, v in entry.items() if v is not None}
    line = json.dumps(compact, default=str) + "\n"

    with _RING_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()
        _RECENT_LOGS.appendleft(compact)

    return compact


def get_recent_logs(limit: int = 60) -> list[dict[str, Any]]:
    """Returns up to `limit` most recent structured security log events."""
    bounded = max(1, min(limit, 250))
    with _RING_LOCK:
        return list(_RECENT_LOGS)[:bounded]


def clear_recent_logs() -> None:
    """Clears the in-memory telemetry preview buffer (invoked on demo reset)."""
    with _RING_LOCK:
        _RECENT_LOGS.clear()
