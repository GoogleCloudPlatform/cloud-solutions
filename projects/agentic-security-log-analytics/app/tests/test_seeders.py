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

"""Unit tests verifying Spanner and 30-day BigQuery seeder invariants."""

import collections
import datetime
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from data import seed_entrypoint
from data.bq_log_seed import (
    ATO_ATTACKER_IP,
    ATO_FAILURE_COUNT,
    ATO_TARGET_USER_ID,
    IDOR_ATTACKER_IP,
    IDOR_DISTINCT_VICTIMS,
    IDOR_ORDER_SCRAPE_COUNT,
    IDOR_PII_SCRAPE_COUNT,
    IDOR_SESSION_USER_ID,
    SQLI_ATTACKER_IP,
    iter_historical_log_triples,
    write_ndjson_files,
)
from data.spanner_seed import (
    build_seed_orders_and_items,
    build_seed_products,
    build_seed_users,
)


class TestDataSeeders(unittest.TestCase):
    """Validates Spanner fixtures, 1:1 trace_id invariant, and Scenario 1."""

    def test_spanner_seed_builders_cover_personas_and_victims(self) -> None:
        """Verifies persona IDs, order ranges, and non-secret hashes."""
        products = build_seed_products()
        users = build_seed_users()
        orders, items = build_seed_orders_and_items(users, products)

        self.assertEqual(len(products), 16)
        self.assertEqual(len(users), 52)
        self.assertEqual(len(orders), 61)
        self.assertEqual(len(items), 61)

        user_ids = {u["user_id"] for u in users}
        self.assertTrue({1001, 2048, 3072}.issubset(user_ids))
        for user in users:
            self.assertTrue(
                user["password_hash"].startswith("demo_sha256_placeholder_")
            )

        non_1001_owners = {
            o["user_id"] for o in orders if o["order_id"] >= 90107
        }
        self.assertEqual(len(non_1001_owners), IDOR_DISTINCT_VICTIMS)

    def test_bq_log_seed_cardinality_and_scenario_1_predicates(self) -> None:
        """Asserts 1:1 trace_id uniqueness and all three Scenario 1 queries."""
        fixed_now = datetime.datetime(
            2026, 12, 3, 12, 0, 0, tzinfo=datetime.timezone.utc
        )
        triples = list(
            iter_historical_log_triples(
                project_id="demo-project",
                baseline_traces=300,
                now_utc=fixed_now,
            )
        )

        # Strict 1:1:1 trace_id cardinality across all three tables.
        app_ids = [t[0]["trace_id"] for t in triples]
        http_ids = [t[1]["trace_id"] for t in triples]
        spanner_ids = [t[2]["trace_id"] for t in triples]
        self.assertEqual(len(set(app_ids)), len(triples))
        self.assertEqual(app_ids, http_ids)
        self.assertEqual(app_ids, spanner_ids)

        # Scenario 1.1 SQLi regex OR status_code = 3 predicate.
        sqli_re = re.compile(
            r"(?i)(\bUNION\s+(ALL\s+)?SELECT\b|"
            r"\bOR\s+['\"]?1['\"]?\s*=\s*['\"]?1|"
            r"\bINFORMATION_SCHEMA\b|\bSPANNER_SYS\b|--|/\*)"
        )
        sqli_hits = [
            (a, s)
            for a, _h, s in triples
            if sqli_re.search(s["sql_text"]) or s["status_code"] == 3
        ]
        self.assertEqual(len(sqli_hits), 12)
        self.assertTrue(
            all(a["client_ip"] == SQLI_ATTACKER_IP for a, _ in sqli_hits)
        )
        self.assertEqual(
            sum(1 for _, s in sqli_hits if s["status_code"] == 3), 5
        )
        self.assertIn(250, [s["rows_returned"] for _, s in sqli_hits])

        # Scenario 1.2 ATO GROUP BY (client_ip, geo_country, target_user_id)
        # HAVING failed_logins >= 15 AND successful_logins >= 1.
        ato_groups: dict[tuple, dict[str, int]] = collections.defaultdict(
            lambda: {"fail": 0, "ok": 0, "profile": 0}
        )
        for app_row, _h, _s in triples:
            ev = app_row["event_type"]
            if ev not in (
                "AUTH_FAILURE",
                "AUTH_SUCCESS",
                "SENSITIVE_PROFILE_CHANGE",
            ):
                continue
            key = (
                app_row["client_ip"],
                app_row["geo_country"],
                app_row["target_user_id"],
            )
            if ev == "AUTH_FAILURE":
                ato_groups[key]["fail"] += 1
            elif ev == "AUTH_SUCCESS":
                ato_groups[key]["ok"] += 1
            else:
                ato_groups[key]["profile"] += 1

        matched_ato = [
            (key, stats)
            for key, stats in ato_groups.items()
            if stats["fail"] >= 15 and stats["ok"] >= 1
        ]
        self.assertEqual(len(matched_ato), 1)
        (ip, country, target_uid), stats = matched_ato[0]
        self.assertEqual(
            (ip, country, target_uid),
            (ATO_ATTACKER_IP, "NL", ATO_TARGET_USER_ID),
        )
        self.assertEqual(stats["fail"], ATO_FAILURE_COUNT)
        self.assertEqual(stats["ok"], 1)
        self.assertEqual(stats["profile"], 1)

        # Benign typo AUTH_FAILURE baseline events exist without tripping ATO.
        benign_auth_fails = [
            a
            for a, _h, _s in triples
            if a["attack_category"] == "BENIGN"
            and a["event_type"] == "AUTH_FAILURE"
        ]
        self.assertGreaterEqual(len(benign_auth_fails), 1)

        # Scenario 1.3 IDOR WHERE is_cross_account_access = TRUE.
        idor_rows = [
            a
            for a, _h, _s in triples
            if a["is_cross_account_access"] and a["session_user_id"] is not None
        ]
        self.assertEqual(
            len(idor_rows), IDOR_ORDER_SCRAPE_COUNT + IDOR_PII_SCRAPE_COUNT
        )
        self.assertEqual(
            {r["session_user_id"] for r in idor_rows}, {IDOR_SESSION_USER_ID}
        )
        self.assertEqual(
            {r["client_ip"] for r in idor_rows}, {IDOR_ATTACKER_IP}
        )
        distinct_victims = {r["resource_owner_id"] for r in idor_rows}
        distinct_orders = {
            r["target_order_id"]
            for r in idor_rows
            if r["target_order_id"] is not None
        }
        self.assertEqual(len(distinct_victims), IDOR_DISTINCT_VICTIMS)
        self.assertEqual(len(distinct_orders), IDOR_ORDER_SCRAPE_COUNT)

    def test_write_ndjson_files_streams_valid_json_lines(self) -> None:
        """Verifies NDJSON streaming writes valid JSON lines to temp dir."""
        with tempfile.TemporaryDirectory() as tmp:
            counts = write_ndjson_files(
                Path(tmp), project_id="demo-project", baseline_traces=50
            )
            expected_traces = 50 + 12 + 51 + 94
            self.assertEqual(counts["app_security_events"], expected_traces)
            self.assertEqual(counts["total_rows"], expected_traces * 3)
            sample = (
                (Path(tmp) / "app_security_events.ndjson")
                .read_text(encoding="utf-8")
                .splitlines()[0]
            )
            parsed = json.loads(sample)
            self.assertIn("trace_id", parsed)
            self.assertIn("target_user_id", parsed)
            self.assertIn("target_order_id", parsed)

    def test_seed_entrypoint_missing_project_and_success(self) -> None:
        """Verifies seed_entrypoint.main() error exit and happy path."""
        with mock.patch.dict(os.environ, {"GCP_PROJECT_ID": ""}, clear=False):
            self.assertEqual(seed_entrypoint.main(), 1)

        with (
            mock.patch.dict(
                os.environ,
                {"GCP_PROJECT_ID": "demo-project", "GCP_REGION": "us-central1"},
                clear=False,
            ),
            mock.patch(
                "data.seed_entrypoint.seed_spanner",
                return_value={"users": 51},
            ) as mock_sp,
            mock.patch(
                "data.seed_entrypoint.seed_bigquery_logs",
                return_value={"total_rows": 100},
            ) as mock_bq,
        ):
            self.assertEqual(seed_entrypoint.main(), 0)
            mock_sp.assert_called_once()
            mock_bq.assert_called_once()


if __name__ == "__main__":
    unittest.main()
