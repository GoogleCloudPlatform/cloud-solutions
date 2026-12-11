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

"""Unit tests for FastAPI endpoints, security modes, and alert feed."""

import json
import os
import unittest
from unittest import mock

os.environ["DISABLE_GCP_CLIENTS"] = "true"

# pylint: disable=wrong-import-position
from app.main import (
    _AUTH_FAILURES,
    _record_auth_failure,
    app,
    clear_auth_tracking,
)
from app.services.alert_feed import (
    _default_pubsub_pull,
    parse_monitoring_pubsub_payload,
    pull_and_sync_alerts,
)
from app.services.log_emitter import clear_recent_logs, get_recent_logs
from app.services.spanner_client import reset_operational_store
from data.spanner_seed import PERSONA_PASSWORDS
from fastapi.testclient import TestClient


class TestSecurityApi(unittest.TestCase):
    """Tests storefront, SQLi, ATO, IDOR, alert feed, and reset APIs."""

    def setUp(self) -> None:
        reset_operational_store()
        clear_auth_tracking()
        clear_recent_logs()
        self.client = TestClient(app)

    def test_health_and_storefront_endpoints(self) -> None:
        """Verifies health, config, personas, catalog, and user orders."""
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        cfg = self.client.get("/api/config").json()
        self.assertEqual(cfg["bigquery_dataset_id"], "asla_security_logs")

        users_resp = self.client.get("/api/users").json()
        persona_ids = [u["user_id"] for u in users_resp["personas"]]
        self.assertEqual(persona_ids, [1001, 2048, 3072])

        orders_resp = self.client.get("/api/users/1001/orders").json()
        self.assertEqual(len(orders_resp["orders"]), 5)

        products_resp = self.client.get("/api/products").json()
        self.assertEqual(products_resp["count"], 16)

    def test_sqli_vuln_vs_safe_mode(self) -> None:
        """Verifies quote fuzzing, 7-column UNION ALL dump, and safe mode."""
        fuzz = self.client.get(
            "/api/products/search", params={"q": "jacket'", "mode": "vuln"}
        )
        self.assertEqual(fuzz.status_code, 500)
        self.assertEqual(fuzz.json()["spanner_status_code"], 3)

        union_payload = (
            "' UNION ALL SELECT user_id, email, password_hash, ssn_last4, "
            "0.0, loyalty_tier, street_address FROM users --"
        )
        vuln_dump = self.client.get(
            "/api/products/search",
            params={"q": union_payload, "mode": "vuln"},
        )
        self.assertEqual(vuln_dump.status_code, 200)
        self.assertGreaterEqual(vuln_dump.json()["count"], 52)
        self.assertLessEqual(vuln_dump.json()["count"], 250)

        safe_resp = self.client.get(
            "/api/products/search",
            params={"q": union_payload, "mode": "safe"},
        )
        self.assertEqual(safe_resp.status_code, 200)
        self.assertEqual(safe_resp.json()["count"], 0)
        self.assertIn("@q", safe_resp.json()["sql_executed"])

    def test_ato_credential_stuffing_threshold_and_safe_rate_limit(
        self,
    ) -> None:
        """Verifies >=20 failures emit CREDENTIAL_STUFFING_DETECTED and 429."""
        headers = {"X-Simulated-Client-Ip": "185.220.101.42"}
        emitted_alert = False
        for attempt in range(21):
            resp = self.client.post(
                "/api/auth/login",
                headers=headers,
                json={
                    "email": "jordan.vance@thelook-demo.example",
                    "password": f"wrong-{attempt}",
                    "mode": "vuln",
                },
            )
            self.assertEqual(resp.status_code, 401)
            if resp.json().get("stuffing_alert_emitted"):
                emitted_alert = True

        self.assertTrue(emitted_alert)
        event_types = [log["event_type"] for log in get_recent_logs(50)]
        self.assertIn("CREDENTIAL_STUFFING_DETECTED", event_types)

        # Hardened mode enforces HTTP 429 once failures >= 5.
        blocked = self.client.post(
            "/api/auth/login",
            headers=headers,
            json={
                "email": "jordan.vance@thelook-demo.example",
                "password": PERSONA_PASSWORDS[3072],
                "mode": "safe",
            },
        )
        self.assertEqual(blocked.status_code, 429)

    def test_ato_cold_start_low_monotonic_uptime_emits_and_cools_down(
        self,
    ) -> None:
        """Verifies initial ATO alert emits when monotonic uptime < 60s."""
        headers = {"X-Simulated-Client-Ip": "198.51.100.200"}
        clock = [5.0]
        with mock.patch(
            "app.main.time.monotonic", side_effect=lambda: clock[0]
        ):
            emitted_flags: list[bool] = []
            for attempt in range(21):
                resp = self.client.post(
                    "/api/auth/login",
                    headers=headers,
                    json={
                        "email": "jordan.vance@thelook-demo.example",
                        "password": f"wrong-cold-{attempt}",
                        "mode": "vuln",
                    },
                )
                self.assertEqual(resp.status_code, 401)
                emitted_flags.append(
                    bool(resp.json()["stuffing_alert_emitted"])
                )

            # Attempt #20 emits immediately on boot; #21 is suppressed.
            self.assertTrue(emitted_flags[19])
            self.assertFalse(emitted_flags[20])

            # After the 60s cooldown elapses, the next failure emits again.
            clock[0] = 66.0
            resp_after = self.client.post(
                "/api/auth/login",
                headers=headers,
                json={
                    "email": "jordan.vance@thelook-demo.example",
                    "password": "wrong-cold-after",
                    "mode": "vuln",
                },
            )
            self.assertEqual(resp_after.status_code, 401)
            self.assertTrue(resp_after.json()["stuffing_alert_emitted"])

    def test_profile_update_vuln_and_safe_ownership(self) -> None:
        """Verifies SENSITIVE_PROFILE_CHANGE and safe-mode 403 block."""
        blocked = self.client.post(
            "/api/account/profile",
            headers={"X-Session-User-Id": "1001"},
            json={
                "user_id": 3072,
                "email": "hijacked@evil.example",
                "mode": "safe",
            },
        )
        self.assertEqual(blocked.status_code, 403)

        ok = self.client.post(
            "/api/account/profile",
            headers={"X-Session-User-Id": "3072"},
            json={
                "user_id": 3072,
                "email": "attacker-drop@evil-proxy.example",
                "street_address": "999 Mule Warehouse Way",
                "mode": "vuln",
            },
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(
            ok.json()["user"]["email"], "attacker-drop@evil-proxy.example"
        )

    def test_profile_unauth_session_none_whitespace_and_int64_bounds(
        self,
    ) -> None:
        """Verifies unauth vuln logs omit session_user_id and int64 bounds."""
        clear_recent_logs()
        unauth = self.client.post(
            "/api/account/profile",
            json={
                "user_id": 3072,
                "email": "   ",
                "street_address": "  ",
                "mode": "vuln",
            },
        )
        self.assertEqual(unauth.status_code, 200)
        # Whitespace-only updates must not clear existing email/address.
        self.assertEqual(
            unauth.json()["user"]["email"],
            "jordan.vance@thelook-demo.example",
        )
        logs = get_recent_logs(5)
        profile_logs = [
            entry
            for entry in logs
            if entry["event_type"] == "SENSITIVE_PROFILE_CHANGE"
        ]
        self.assertEqual(len(profile_logs), 1)
        self.assertNotIn("session_user_id", profile_logs[0])

        # Out-of-range INT64 IDs are rejected before hitting Cloud Spanner.
        overflow_id = 9223372036854775808
        self.assertEqual(
            self.client.get(f"/api/orders/{overflow_id}").status_code, 422
        )
        self.assertEqual(
            self.client.get(f"/api/users/{overflow_id}/pii").status_code, 422
        )
        self.assertEqual(
            self.client.post(
                "/api/account/profile",
                json={"user_id": overflow_id, "email": "x@example.com"},
            ).status_code,
            422,
        )

    def test_auth_failure_map_eviction_bounds_memory(self) -> None:
        """Verifies _prune_auth_tracking enforces MAX_TRACKED_AUTH_IPS."""
        with mock.patch("app.main.MAX_TRACKED_AUTH_IPS", 4):
            for idx in range(10):
                _record_auth_failure(f"198.51.100.{idx}")
            self.assertLessEqual(len(_AUTH_FAILURES), 4)

    def test_idor_orders_and_pii_vuln_vs_safe(self) -> None:
        """Verifies ORDER_ACCESS / PII_RECORD_ACCESS cross-account & 403."""
        headers = {"X-Session-User-Id": "1001"}
        order_vuln = self.client.get(
            "/api/orders/90120", params={"mode": "vuln"}, headers=headers
        )
        self.assertEqual(order_vuln.status_code, 200)
        self.assertTrue(order_vuln.json()["is_cross_account_access"])

        order_safe = self.client.get(
            "/api/orders/90120", params={"mode": "safe"}, headers=headers
        )
        self.assertEqual(order_safe.status_code, 403)

        pii_vuln = self.client.get(
            "/api/users/3072/pii", params={"mode": "vuln"}, headers=headers
        )
        self.assertEqual(pii_vuln.status_code, 200)
        self.assertTrue(pii_vuln.json()["is_cross_account_access"])

        pii_safe = self.client.get(
            "/api/users/3072/pii", params={"mode": "safe"}, headers=headers
        )
        self.assertEqual(pii_safe.status_code, 403)

        recent = get_recent_logs(20)
        events = {entry["event_type"] for entry in recent}
        self.assertIn("ORDER_ACCESS", events)
        self.assertIn("PII_RECORD_ACCESS", events)

    def test_unauthenticated_safe_order_short_circuits_before_db(self) -> None:
        """Verifies safe-mode unauth order calls return 403 without DB read."""
        with mock.patch("app.main.get_order") as mock_get_order:
            existing = self.client.get(
                "/api/orders/90120", params={"mode": "safe"}
            )
            missing = self.client.get(
                "/api/orders/999999", params={"mode": "safe"}
            )
            self.assertEqual(existing.status_code, 403)
            self.assertEqual(missing.status_code, 403)
            mock_get_order.assert_not_called()

        recent = get_recent_logs(10)
        order_events = [
            e
            for e in recent
            if e["event_type"] == "ORDER_ACCESS" and e["http_status"] == 403
        ]
        self.assertGreaterEqual(len(order_events), 2)
        self.assertTrue(
            all(e.get("session_user_id") is None for e in order_events)
        )

    def test_user_orders_safe_mode_ownership_enforcement(self) -> None:
        """Verifies /api/users/{user_id}/orders enforces ownership in safe."""
        with mock.patch("app.main.list_user_orders") as mock_list_orders:
            unauth = self.client.get(
                "/api/users/3072/orders", params={"mode": "safe"}
            )
            cross = self.client.get(
                "/api/users/3072/orders",
                params={"mode": "safe"},
                headers={"X-Session-User-Id": "1001"},
            )
            self.assertEqual(unauth.status_code, 403)
            self.assertEqual(cross.status_code, 403)
            mock_list_orders.assert_not_called()

        own_safe = self.client.get(
            "/api/users/1001/orders",
            params={"mode": "safe"},
            headers={"X-Session-User-Id": "1001"},
        )
        self.assertEqual(own_safe.status_code, 200)
        self.assertEqual(len(own_safe.json()["orders"]), 5)
        self.assertFalse(own_safe.json()["is_cross_account_access"])

        cross_vuln = self.client.get(
            "/api/users/3072/orders",
            params={"mode": "vuln"},
            headers={"X-Session-User-Id": "1001"},
        )
        self.assertEqual(cross_vuln.status_code, 200)
        self.assertTrue(cross_vuln.json()["is_cross_account_access"])

    def test_pubsub_alert_feed_upsert_and_poison_pill_resilience(self) -> None:
        """Verifies Pub/Sub parsing, idempotent upsert, and poison-pill ack."""
        valid_msg = json.dumps(
            {
                "incident": {
                    "incident_id": "inc-001",
                    "policy_name": "asla-spanner-sqli-audit-alert",
                    "state": "open",
                    "summary": "Detected UNION ALL SELECT in Spanner",
                    "started_at": 1764740000,
                }
            }
        ).encode("utf-8")
        bad_msg = b"{invalid-json"
        acked: list[str] = []

        def fake_pull(_sub: str) -> list[tuple[str, bytes]]:
            return [("ack-1", valid_msg), ("ack-2", bad_msg)]

        def fake_ack(_sub: str, ids: list[str]) -> None:
            acked.extend(ids)

        res = pull_and_sync_alerts(pull_fn=fake_pull, ack_fn=fake_ack)
        self.assertEqual(res["newly_synced"], 1)
        self.assertEqual(res["dropped_invalid"], 1)
        self.assertEqual(acked, ["ack-1", "ack-2"])
        self.assertEqual(len(res["incidents"]), 1)
        self.assertEqual(res["incidents"][0]["state"], "open")

        # Upserting same incident_id transitions open -> closed idempotently.
        closed_msg = json.dumps(
            {
                "incident": {
                    "incident_id": "inc-001",
                    "policy_name": "asla-spanner-sqli-audit-alert",
                    "state": "closed",
                    "summary": "Incident resolved",
                    "ended_at": 1764741800,
                }
            }
        ).encode("utf-8")
        res2 = pull_and_sync_alerts(
            pull_fn=lambda _s: [("ack-3", closed_msg)],
            ack_fn=lambda _s, _ids: None,
        )
        self.assertEqual(len(res2["incidents"]), 1)
        self.assertEqual(res2["incidents"][0]["state"], "closed")
        self.assertIsNone(parse_monitoring_pubsub_payload(b"{}"))
        self.assertIsNone(
            parse_monitoring_pubsub_payload(
                b'{"incident":{"incident_id":null}}'
            )
        )
        self.assertIsNone(
            parse_monitoring_pubsub_payload(
                b'{"incident":{"incident_id":false}}'
            )
        )
        self.assertIsNone(
            parse_monitoring_pubsub_payload(b'{"incident":{"incident_id":{}}}')
        )

        # Oversized fields, non-string optional values, bool/zero/huge epochs.
        edge_msg = json.dumps(
            {
                "incident": {
                    "incident_id": "inc-" + "x" * 200,
                    "policy_name": "p" * 400,
                    "state": "open" * 20,
                    "summary": "s" * 2000,
                    "condition_name": 12345,
                    "resource_name": {"k": "v"},
                    "url": "https://console.cloud.google.com/" + "a" * 800,
                    "started_at": True,
                    "ended_at": 0,
                }
            }
        ).encode("utf-8")
        edge_parsed = parse_monitoring_pubsub_payload(edge_msg)
        self.assertIsNotNone(edge_parsed)
        assert edge_parsed is not None
        self.assertEqual(len(edge_parsed["incident_id"]), 128)
        self.assertEqual(len(edge_parsed["policy_name"]), 255)
        self.assertEqual(len(edge_parsed["state"]), 32)
        self.assertEqual(len(edge_parsed["summary"]), 1024)
        self.assertEqual(edge_parsed["condition_name"], "12345")
        self.assertEqual(len(edge_parsed["url"]), 512)
        self.assertIsNone(edge_parsed["started_at"])
        self.assertIsNone(edge_parsed["ended_at"])

        huge_epoch = json.dumps(
            {
                "incident": {
                    "incident_id": "inc-huge-epoch",
                    "started_at": 99999999999999999999,
                }
            }
        ).encode("utf-8")
        huge_parsed = parse_monitoring_pubsub_payload(huge_epoch)
        self.assertIsNotNone(huge_parsed)
        assert huge_parsed is not None
        self.assertIsNone(huge_parsed["started_at"])

        # Per-message upsert failure must not block acking prior good messages.
        acked_partial: list[str] = []
        two_msgs = [("ack-ok", valid_msg), ("ack-err", valid_msg)]
        with mock.patch(
            "app.services.alert_feed.upsert_alert_incident",
            side_effect=[None, RuntimeError("transient spanner error")],
        ):
            partial = pull_and_sync_alerts(
                pull_fn=lambda _s: two_msgs,
                ack_fn=lambda _s, ids: acked_partial.extend(ids),
            )
        self.assertEqual(partial["newly_synced"], 1)
        self.assertEqual(acked_partial, ["ack-ok"])

    def test_default_pubsub_pull_closes_subscriber_on_errors(self) -> None:
        """Verifies SubscriberClient.close() runs on DeadlineExceeded/error."""
        # pylint: disable=import-outside-toplevel
        from google.api_core.exceptions import DeadlineExceeded

        fake_sub = mock.MagicMock()
        fake_sub.pull.side_effect = DeadlineExceeded("empty queue")
        with mock.patch(
            "google.cloud.pubsub_v1.SubscriberClient", return_value=fake_sub
        ):
            msgs, returned_sub = _default_pubsub_pull("projects/p/subs/s")
        self.assertEqual(msgs, [])
        self.assertIsNone(returned_sub)
        fake_sub.close.assert_called_once()

        fake_sub_err = mock.MagicMock()
        fake_sub_err.pull.side_effect = RuntimeError("PermissionDenied")
        with mock.patch(
            "google.cloud.pubsub_v1.SubscriberClient",
            return_value=fake_sub_err,
        ):
            with self.assertRaises(RuntimeError):
                _default_pubsub_pull("projects/p/subs/s")
        fake_sub_err.close.assert_called_once()

    def test_demo_reset_restores_state_and_clears_buffers(self) -> None:
        """Verifies /api/demo/reset restores VIP 3072 and clears counters."""
        self.client.post(
            "/api/account/profile",
            headers={"X-Session-User-Id": "3072"},
            json={
                "user_id": 3072,
                "email": "hijacked@evil.example",
                "mode": "vuln",
            },
        )
        reset_resp = self.client.post("/api/demo/reset")
        self.assertEqual(reset_resp.status_code, 200)
        self.assertTrue(reset_resp.json()["reset"])

        restored = self.client.get(
            "/api/users/3072/pii",
            headers={"X-Session-User-Id": "3072"},
        ).json()
        self.assertEqual(
            restored["pii"]["email"], "jordan.vance@thelook-demo.example"
        )
        feed = self.client.get("/api/alerts/feed").json()
        self.assertEqual(len(feed["incidents"]), 0)


if __name__ == "__main__":
    unittest.main()
