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

"""Pub/Sub pull alert feed consumer backed by Spanner alert_incidents."""

import datetime
import json
import os
from typing import Any

from app.services.log_emitter import emit_security_event
from app.services.spanner_client import (
    list_alert_incidents,
    upsert_alert_incident,
)

PULL_MAX_MESSAGES = 20
PULL_TIMEOUT_SECONDS = 3.0


def _epoch_to_datetime(value: Any) -> datetime.datetime | None:
    """Converts a Unix epoch integer/float or ISO string to UTC datetime."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        try:
            return datetime.datetime.fromtimestamp(
                value, tz=datetime.timezone.utc
            )
        except (ValueError, OverflowError, OSError):
            return None
    if isinstance(value, str):
        try:
            return datetime.datetime.fromisoformat(
                value.replace("Z", "+00:00")
            ).astimezone(datetime.timezone.utc)
        except ValueError:
            return None
    return None


def _optional_str(value: Any, max_len: int) -> str | None:
    """Coerces an optional payload field to a bounded string or None."""
    if value is None:
        return None
    text = str(value).strip()
    return text[:max_len] if text else None


def _extract_incident_id(raw: Any) -> str | None:
    """Accepts only non-empty scalar string or int incident IDs."""
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        return None
    text = str(raw).strip()[:128]
    return text or None


def parse_monitoring_pubsub_payload(
    raw_bytes: bytes,
) -> dict[str, Any] | None:
    """Parses a Cloud Monitoring Pub/Sub notification payload safely."""
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None

    if not isinstance(payload, dict):
        return None

    incident = payload.get("incident")
    if not isinstance(incident, dict):
        return None

    incident_id = _extract_incident_id(incident.get("incident_id"))
    if not incident_id:
        return None

    return {
        "incident_id": incident_id,
        "policy_name": str(
            incident.get("policy_name") or "Cloud Monitoring Alert"
        )[:255],
        "state": str(incident.get("state") or "open").lower()[:32],
        "summary": str(
            incident.get("summary")
            or incident.get("condition_name")
            or "Log-based alert triggered"
        )[:1024],
        "condition_name": _optional_str(incident.get("condition_name"), 255),
        "resource_name": _optional_str(incident.get("resource_name"), 512),
        "url": _optional_str(incident.get("url"), 512),
        "started_at": _epoch_to_datetime(incident.get("started_at")),
        "ended_at": _epoch_to_datetime(incident.get("ended_at")),
        "received_at": datetime.datetime.now(datetime.timezone.utc),
    }


def _default_pubsub_pull(
    subscription_path: str,
) -> tuple[list[tuple[str, bytes]], Any]:
    """Pulls bounded messages from Pub/Sub; treats empty queue as no-op."""
    # pylint: disable=import-outside-toplevel
    from google.api_core.exceptions import DeadlineExceeded
    from google.cloud import pubsub_v1

    subscriber = pubsub_v1.SubscriberClient()
    try:
        response = subscriber.pull(
            request={
                "subscription": subscription_path,
                "max_messages": PULL_MAX_MESSAGES,
            },
            timeout=PULL_TIMEOUT_SECONDS,
        )
    except DeadlineExceeded:
        subscriber.close()
        return [], None
    except Exception:
        subscriber.close()
        raise

    messages = [
        (msg.ack_id, msg.message.data) for msg in response.received_messages
    ]
    return messages, subscriber


def pull_and_sync_alerts(
    pull_fn: Any = None,
    ack_fn: Any = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Pulls pending Pub/Sub alert notifications, upserts to Spanner, returns.

    Guarantees:
    - DeadlineExceeded on an empty queue returns existing Spanner history.
    - Malformed JSON poison-pill messages are logged as WARNING and acked so
      they do not loop indefinitely.
    - Valid incidents are upserted into Spanner before acking Pub/Sub.
    """
    disable_gcp = os.getenv("DISABLE_GCP_CLIENTS", "false").lower() == "true"
    project_id = os.getenv("GCP_PROJECT_ID", "")
    sub_name = os.getenv("PUBSUB_ALERT_SUBSCRIPTION", "")

    pulled_count = 0
    invalid_count = 0

    if pull_fn is not None or (not disable_gcp and project_id and sub_name):
        sub_path = (
            sub_name
            if sub_name.startswith("projects/")
            else f"projects/{project_id}/subscriptions/{sub_name}"
        )
        subscriber = None
        try:
            if pull_fn is not None:
                messages = pull_fn(sub_path)
            else:
                messages, subscriber = _default_pubsub_pull(sub_path)

            ack_ids: list[str] = []
            for ack_id, raw_bytes in messages:
                parsed = parse_monitoring_pubsub_payload(raw_bytes)
                if parsed is None:
                    invalid_count += 1
                    emit_security_event(
                        event_type="ALERT_FEED_MALFORMED_PAYLOAD",
                        severity="WARNING",
                        error_message=(
                            "Dropped malformed Pub/Sub alert payload."
                        ),
                    )
                    ack_ids.append(ack_id)
                    continue

                try:
                    upsert_alert_incident(parsed)
                except (ValueError, TypeError) as msg_exc:
                    invalid_count += 1
                    emit_security_event(
                        event_type="ALERT_FEED_MALFORMED_PAYLOAD",
                        severity="WARNING",
                        error_message=str(msg_exc),
                    )
                    ack_ids.append(ack_id)
                    continue
                # pylint: disable-next=broad-exception-caught
                except Exception as exc:
                    emit_security_event(
                        event_type="ALERT_FEED_SYNC_ERROR",
                        severity="WARNING",
                        error_message=str(exc),
                    )
                    continue

                pulled_count += 1
                ack_ids.append(ack_id)

            if ack_ids:
                if ack_fn is not None:
                    ack_fn(sub_path, ack_ids)
                elif subscriber is not None:
                    subscriber.acknowledge(
                        request={
                            "subscription": sub_path,
                            "ack_ids": ack_ids,
                        }
                    )
        except Exception as exc:  # pylint: disable=broad-exception-caught
            emit_security_event(
                event_type="ALERT_FEED_SYNC_ERROR",
                severity="WARNING",
                error_message=str(exc),
            )
        finally:
            if subscriber is not None:
                subscriber.close()

    incidents = list_alert_incidents(limit=limit)
    return {
        "incidents": incidents,
        "newly_synced": pulled_count,
        "dropped_invalid": invalid_count,
        "source": "pubsub_spanner",
    }
