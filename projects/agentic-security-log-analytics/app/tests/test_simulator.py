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

"""Unit tests for dual-mode simulator dispatch and SSRF host validation."""

import asyncio
import os
import unittest
from unittest import mock

os.environ["DISABLE_GCP_CLIENTS"] = "true"

# pylint: disable=wrong-import-position
import httpx
from app.main import app, clear_auth_tracking
from app.services.attack_runner import resolve_target_base_url, run_simulation
from app.services.log_emitter import clear_recent_logs
from app.services.spanner_client import get_user_pii, reset_operational_store
from fastapi.testclient import TestClient


class TestAttackSimulator(unittest.TestCase):
    """Tests Decision 4B target resolution, SSRF guard, and async bursts."""

    def setUp(self) -> None:
        reset_operational_store()
        clear_auth_tracking()
        clear_recent_logs()

    def test_resolve_target_base_url_loopback_iap(self) -> None:
        """Uses 127.0.0.1 loopback when ENABLE_IAP is enabled."""
        url, mode = resolve_target_base_url(
            host_header="asla-web-app-xyz-uc.a.run.app",
            forwarded_proto="https",
            enable_iap=True,
        )
        self.assertEqual(mode, "loopback_iap")
        self.assertTrue(url.startswith("http://127.0.0.1:"))

    def test_resolve_target_base_url_allowlist_and_ssrf_rejection(self) -> None:
        """Accepts *.run.app / localhost and rejects untrusted Host headers."""
        url, mode = resolve_target_base_url(
            host_header="asla-web-app-abc-uc.a.run.app",
            forwarded_proto="https",
            enable_iap=False,
        )
        self.assertEqual(url, "https://asla-web-app-abc-uc.a.run.app")
        self.assertEqual(mode, "external_url")

        local_url, _ = resolve_target_base_url(
            host_header="localhost:8088",
            forwarded_proto=None,
            enable_iap=False,
        )
        self.assertEqual(local_url, "http://localhost:8088")

        with self.assertRaises(ValueError):
            resolve_target_base_url(
                host_header="metadata.google.internal",
                forwarded_proto="http",
                enable_iap=False,
            )

        with self.assertRaises(ValueError):
            resolve_target_base_url(
                host_header="evil.example.com",
                forwarded_proto="https",
                enable_iap=False,
            )

        for bad_port_host in ("localhost:0", "localhost:99999"):
            with self.assertRaises(ValueError):
                resolve_target_base_url(
                    host_header=bad_port_host,
                    forwarded_proto="http",
                    enable_iap=False,
                )

    def test_resolve_target_base_url_pinned_host_and_https_only(self) -> None:
        """Enforces https for .run.app and prefers pinned target host."""
        # Non-localhost .run.app must never downgrade to http.
        forced_https, _ = resolve_target_base_url(
            host_header="asla-web-app-abc-uc.a.run.app",
            forwarded_proto="http",
            enable_iap=False,
        )
        self.assertEqual(forced_https, "https://asla-web-app-abc-uc.a.run.app")

        # Pinned SIMULATOR_TARGET_HOST overrides untrusted caller Host headers.
        pinned_url, mode = resolve_target_base_url(
            host_header="other-tenant-svc.a.run.app",
            forwarded_proto="http",
            enable_iap=False,
            pinned_target_host="asla-web-app-2327515782.us-central1.run.app",
        )
        self.assertEqual(mode, "external_url")
        self.assertEqual(
            pinned_url, "https://asla-web-app-2327515782.us-central1.run.app"
        )

        with mock.patch.dict(
            os.environ,
            {
                "SIMULATOR_TARGET_HOST": (
                    "asla-web-app-2327515782.us-central1.run.app"
                )
            },
        ):
            env_url, _ = resolve_target_base_url(
                host_header="evil.example.com",
                forwarded_proto="http",
                enable_iap=False,
            )
            self.assertEqual(
                env_url, "https://asla-web-app-2327515782.us-central1.run.app"
            )

        with self.assertRaises(ValueError):
            resolve_target_base_url(
                host_header="localhost:8080",
                forwarded_proto="http",
                enable_iap=False,
                pinned_target_host="evil.example.com",
            )

    def test_run_full_simulation_vuln_and_safe_modes(self) -> None:
        """Executes sqli, ato, and idor against ASGI app transport."""
        transport = httpx.ASGITransport(app=app)
        vuln_report = asyncio.run(
            run_simulation(
                "all",
                base_url="http://localhost:8080",
                mode="vuln",
                transport=transport,
            )
        )
        self.assertIn("sqli", vuln_report["results"])
        self.assertIn("ato", vuln_report["results"])
        self.assertIn("idor", vuln_report["results"])

        sqli_codes = [s["status_code"] for s in vuln_report["results"]["sqli"]]
        self.assertEqual(sqli_codes, [500, 200, 200, 200])

        ato_steps = vuln_report["results"]["ato"]
        self.assertEqual(ato_steps[-2]["status_code"], 200)
        self.assertEqual(ato_steps[-1]["status_code"], 200)

        idor_codes = [s["status_code"] for s in vuln_report["results"]["idor"]]
        self.assertTrue(all(code == 200 for code in idor_codes))

        # Re-run in safe mode after reset and confirm attacks are blocked.
        reset_operational_store()
        clear_auth_tracking()
        safe_report = asyncio.run(
            run_simulation(
                "all",
                base_url="http://localhost:8080",
                mode="safe",
                transport=transport,
            )
        )
        safe_sqli_codes = [
            s["status_code"] for s in safe_report["results"]["sqli"]
        ]
        self.assertEqual(safe_sqli_codes, [200, 200, 200, 200])
        self.assertEqual(safe_report["results"]["ato"][-2]["status_code"], 429)
        self.assertEqual(safe_report["results"]["ato"][-1]["status_code"], 403)
        vip_after_safe, _ = get_user_pii(3072)
        self.assertIsNotNone(vip_after_safe)
        assert vip_after_safe is not None
        self.assertEqual(
            vip_after_safe["email"], "jordan.vance@thelook-demo.example"
        )
        safe_idor_codes = [
            s["status_code"] for s in safe_report["results"]["idor"]
        ]
        self.assertTrue(all(code == 403 for code in safe_idor_codes))

    def test_unsupported_scenario_raises(self) -> None:
        """Rejects unknown scenario names."""
        with self.assertRaises(ValueError):
            asyncio.run(
                run_simulation(
                    "ddos",
                    base_url="http://localhost:8080",
                    transport=httpx.ASGITransport(app=app),
                )
            )

    def test_repeat_ato_run_without_reset_still_compromises_vip(self) -> None:
        """Verifies back-to-back ATO bursts resolve VIP 3072's live email."""
        transport = httpx.ASGITransport(app=app)
        first = asyncio.run(
            run_simulation(
                "ato",
                base_url="http://localhost:8080",
                mode="vuln",
                transport=transport,
            )
        )
        second = asyncio.run(
            run_simulation(
                "ato",
                base_url="http://localhost:8080",
                mode="vuln",
                transport=transport,
            )
        )
        self.assertEqual(first["results"]["ato"][-2]["status_code"], 200)
        self.assertEqual(second["results"]["ato"][-2]["status_code"], 200)
        self.assertEqual(second["results"]["ato"][-1]["status_code"], 200)

    def test_api_simulate_endpoint_validation(self) -> None:
        """Verifies POST /api/simulate rejects untrusted Host and bad names."""
        client = TestClient(app)
        bad_host = client.post(
            "/api/simulate/sqli",
            headers={"Host": "evil.example.com"},
            json={"mode": "vuln"},
        )
        self.assertEqual(bad_host.status_code, 400)

        bad_port = client.post(
            "/api/simulate/sqli",
            headers={"Host": "localhost:99999"},
            json={"mode": "vuln"},
        )
        self.assertEqual(bad_port.status_code, 400)

        bad_scenario = client.post(
            "/api/simulate/ddos",
            headers={"Host": "localhost:8080"},
            json={"mode": "vuln"},
        )
        self.assertEqual(bad_scenario.status_code, 400)

        # Header X-Security-Mode: safe must not be overridden by empty JSON {}.
        captured: dict[str, str] = {}

        async def fake_run(
            scenario: str, *, base_url: str, mode: str = "vuln"
        ) -> dict[str, object]:
            captured["mode"] = mode
            return {
                "scenario": scenario,
                "mode": mode,
                "target_base_url": base_url,
                "results": {},
            }

        with mock.patch("app.main.run_simulation", side_effect=fake_run):
            safe_hdr = client.post(
                "/api/simulate/sqli",
                headers={
                    "Host": "localhost:8080",
                    "X-Security-Mode": "safe",
                },
                json={},
            )
        self.assertEqual(safe_hdr.status_code, 200)
        self.assertEqual(captured.get("mode"), "safe")


if __name__ == "__main__":
    unittest.main()
