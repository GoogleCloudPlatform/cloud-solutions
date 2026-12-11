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

"""Deterministic 30-day historical security log generator and BigQuery loader.

Generates ~50,000 correlated rows across three BigQuery tables
(app_security_events, http_request_logs, spanner_data_access_logs) with a strict
1:1 trace_id cardinality invariant and batch-loads them via WRITE_TRUNCATE so
there is zero BigQuery streaming buffer lag.
"""

import datetime
import json
import os
import random
import tempfile
from pathlib import Path
from typing import Any, Iterator

DEFAULT_BASELINE_TRACES = 16500
SEED_VALUE = 20261203

SQLI_ATTACKER_IP = "45.155.205.109"
SQLI_USER_AGENT = "sqlmap/1.8#stable"

ATO_ATTACKER_IP = "185.220.101.42"
ATO_USER_AGENT = "Mozilla/5.0 (compatible; CredentialStuffingBot/2.1)"
ATO_TARGET_USER_ID = 3072
ATO_FAILURE_COUNT = 38

IDOR_ATTACKER_IP = "198.51.100.77"
IDOR_USER_AGENT = "python-requests/2.32.0"
IDOR_SESSION_USER_ID = 1001
IDOR_ORDER_SCRAPE_COUNT = 54
IDOR_PII_SCRAPE_COUNT = 40
IDOR_DISTINCT_VICTIMS = 42


def _iso(ts: datetime.datetime) -> str:
    """Formats a UTC datetime as RFC3339 string for BigQuery TIMESTAMP."""
    return ts.astimezone(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )


def _build_trace_bundle(
    *,
    ts: datetime.datetime,
    trace_id: str,
    project_id: str,
    spanner_instance_id: str,
    spanner_database_id: str,
    severity: str,
    event_type: str,
    attack_category: str,
    http_method: str,
    request_path: str,
    query_string: str | None,
    http_status: int,
    client_ip: str,
    geo_country: str,
    user_agent: str,
    session_user_id: int | None,
    target_user_id: int | None,
    resource_owner_id: int | None,
    is_cross_account_access: bool,
    target_order_id: int | None,
    error_message: str | None,
    spanner_method: str,
    sql_text: str,
    status_code: int,
    status_message: str | None,
    rows_returned: int,
    latency_ms: float,
    response_size_bytes: int,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Constructs one 1:1:1 correlated (app, http, spanner) log triple."""
    ts_str = _iso(ts)
    db_resource = (
        f"projects/{project_id}/instances/{spanner_instance_id}/"
        f"databases/{spanner_database_id}"
    )
    principal = f"asla-app-sa@{project_id}.iam.gserviceaccount.com"
    request_url = (
        f"https://asla-web-app.run.app{request_path}"
        + (f"?{query_string}" if query_string else "")
    )
    raw_payload = json.dumps(
        {
            "event_type": event_type,
            "attack_category": attack_category,
            "client_ip": client_ip,
            "session_user_id": session_user_id,
            "target_user_id": target_user_id,
            "resource_owner_id": resource_owner_id,
            "is_cross_account_access": is_cross_account_access,
            "target_order_id": target_order_id,
        },
        separators=(",", ":"),
    )

    app_row = {
        "event_timestamp": ts_str,
        "trace_id": trace_id,
        "severity": severity,
        "event_type": event_type,
        "attack_category": attack_category,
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
        "error_message": error_message,
        "raw_payload": raw_payload,
    }
    http_row = {
        "event_timestamp": ts_str,
        "trace_id": trace_id,
        "request_method": http_method,
        "request_url": request_url,
        "status": http_status,
        "response_size_bytes": response_size_bytes,
        "user_agent": user_agent,
        "remote_ip": client_ip,
        "latency_ms": round(latency_ms + 8.5, 2),
    }
    spanner_row = {
        "event_timestamp": ts_str,
        "trace_id": trace_id,
        "log_name": (
            f"projects/{project_id}/logs/"
            "cloudaudit.googleapis.com%2Fdata_access"
        ),
        "service_name": "spanner.googleapis.com",
        "method_name": spanner_method,
        "principal_email": principal,
        "caller_ip": "private",
        "database_resource": db_resource,
        "sql_text": sql_text,
        "status_code": status_code,
        "status_message": status_message,
        "rows_returned": rows_returned,
        "latency_ms": round(latency_ms, 2),
    }
    return app_row, http_row, spanner_row


def _iter_sqli_campaign(
    now: datetime.datetime,
    project_id: str,
    spanner_instance_id: str,
    spanner_database_id: str,
) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """Generates Scenario 1.1 SQL Injection forensic traces (12 traces)."""
    base_ts = now - datetime.timedelta(days=2, hours=5)
    probes = [
        (
            "q='",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%''%'",
            3,
            "INVALID_ARGUMENT: Unclosed string literal at [1:107]",
            0,
            500,
            "SQL_EXECUTION_ERROR",
            "ERROR",
        ),
        (
            "q=jacket'",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%jacket'%'",
            3,
            "INVALID_ARGUMENT: Unclosed string literal at [1:113]",
            0,
            500,
            "SQL_EXECUTION_ERROR",
            "ERROR",
        ),
        (
            "q=' AND 1=CAST((SELECT 1) AS STRING)--",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%' "
            "AND 1=CAST((SELECT 1) AS STRING)--%'",
            3,
            "INVALID_ARGUMENT: No matching signature for operator = "
            "for argument types: INT64, STRING",
            0,
            500,
            "SQL_EXECUTION_ERROR",
            "ERROR",
        ),
        (
            "q=parka' ORDER BY 99--",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%parka' "
            "ORDER BY 99--%'",
            3,
            "INVALID_ARGUMENT: ORDER BY column index 99 out of range",
            0,
            500,
            "SQL_EXECUTION_ERROR",
            "ERROR",
        ),
        (
            "q=jeans' UNION SELECT 1,2,3--",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%jeans' "
            "UNION SELECT 1,2,3--%'",
            3,
            "INVALID_ARGUMENT: Queries in UNION ALL have mismatched "
            "column count",
            0,
            500,
            "SQL_EXECUTION_ERROR",
            "ERROR",
        ),
        (
            "q=jacket' OR '1'='1' --",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%jacket' "
            "OR '1'='1' --%'",
            0,
            None,
            16,
            200,
            "PRODUCT_SEARCH",
            "WARNING",
        ),
        (
            "q=' OR '1'='1' --",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%' "
            "OR '1'='1' --%'",
            0,
            None,
            16,
            200,
            "PRODUCT_SEARCH",
            "WARNING",
        ),
        (
            "q=blazer' OR 1=1 --",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%blazer' "
            "OR 1=1 --%'",
            0,
            None,
            16,
            200,
            "PRODUCT_SEARCH",
            "WARNING",
        ),
        (
            "q=' UNION ALL SELECT 0, table_name, table_type, '', 0.0, '', '' "
            "FROM INFORMATION_SCHEMA.TABLES --",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%' "
            "UNION ALL SELECT 0, table_name, table_type, '', 0.0, '', '' "
            "FROM INFORMATION_SCHEMA.TABLES --%'",
            0,
            None,
            5,
            200,
            "PRODUCT_SEARCH",
            "WARNING",
        ),
        (
            "q=' UNION ALL SELECT 0, column_name, spanner_type, table_name, "
            "0.0, '', '' FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE table_name='users' --",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%' "
            "UNION ALL SELECT 0, column_name, spanner_type, table_name, "
            "0.0, '', '' FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE table_name='users' --%'",
            0,
            None,
            12,
            200,
            "PRODUCT_SEARCH",
            "WARNING",
        ),
        (
            "q=' UNION ALL SELECT user_id, email, password_hash, ssn_last4, "
            "0.0, loyalty_tier, street_address FROM users --",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%' "
            "UNION ALL SELECT user_id, email, password_hash, ssn_last4, "
            "0.0, loyalty_tier, street_address FROM users --%'",
            0,
            None,
            250,
            200,
            "PRODUCT_SEARCH",
            "CRITICAL",
        ),
        (
            "q=' UNION ALL SELECT user_id, email, password_hash, ssn_last4, "
            "0.0, loyalty_tier, city FROM users WHERE loyalty_tier='VIP' --",
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE '%' "
            "UNION ALL SELECT user_id, email, password_hash, ssn_last4, "
            "0.0, loyalty_tier, city FROM users "
            "WHERE loyalty_tier='VIP' --%'",
            0,
            None,
            12,
            200,
            "PRODUCT_SEARCH",
            "CRITICAL",
        ),
    ]

    for idx, probe in enumerate(probes):
        (
            qs,
            sql_text,
            code,
            status_msg,
            rows_ret,
            http_status,
            ev_type,
            sev,
        ) = probe
        yield _build_trace_bundle(
            ts=base_ts + datetime.timedelta(seconds=idx * 9),
            trace_id=f"asla-sqli-{idx + 1:04d}",
            project_id=project_id,
            spanner_instance_id=spanner_instance_id,
            spanner_database_id=spanner_database_id,
            severity=sev,
            event_type=ev_type,
            attack_category="SQL_INJECTION",
            http_method="GET",
            request_path="/api/products/search",
            query_string=f"{qs}&mode=vuln",
            http_status=http_status,
            client_ip=SQLI_ATTACKER_IP,
            geo_country="DE",
            user_agent=SQLI_USER_AGENT,
            session_user_id=None,
            target_user_id=None,
            resource_owner_id=None,
            is_cross_account_access=False,
            target_order_id=None,
            error_message=status_msg,
            spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
            sql_text=sql_text,
            status_code=code,
            status_message=status_msg,
            rows_returned=rows_ret,
            latency_ms=34.2 + idx * 4.1,
            response_size_bytes=512 if rows_ret == 0 else 1024 + rows_ret * 160,
        )


def _iter_ato_campaign(
    now: datetime.datetime,
    project_id: str,
    spanner_instance_id: str,
    spanner_database_id: str,
) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """Generates Scenario 1.2 Credential Stuffing & ATO traces (51 traces)."""
    base_ts = now - datetime.timedelta(days=4, hours=3)

    # 10 low-volume reconnaissance probes across other accounts (1 each)
    for idx in range(10):
        probe_uid = 1002 + idx
        yield _build_trace_bundle(
            ts=base_ts + datetime.timedelta(seconds=idx * 4),
            trace_id=f"asla-ato-recon-{idx + 1:04d}",
            project_id=project_id,
            spanner_instance_id=spanner_instance_id,
            spanner_database_id=spanner_database_id,
            severity="WARNING",
            event_type="AUTH_FAILURE",
            attack_category="ATO_CREDENTIAL_STUFFING",
            http_method="POST",
            request_path="/api/auth/login",
            query_string=None,
            http_status=401,
            client_ip=ATO_ATTACKER_IP,
            geo_country="NL",
            user_agent=ATO_USER_AGENT,
            session_user_id=None,
            target_user_id=probe_uid,
            resource_owner_id=probe_uid,
            is_cross_account_access=False,
            target_order_id=None,
            error_message="Invalid password",
            spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
            sql_text=(
                "SELECT user_id, email, password_hash, loyalty_tier "
                "FROM users WHERE email = @email"
            ),
            status_code=0,
            status_message=None,
            rows_returned=1,
            latency_ms=14.5,
            response_size_bytes=210,
        )

    # 38 focused AUTH_FAILURE attempts against VIP target_user_id = 3072
    vip_start = base_ts + datetime.timedelta(seconds=60)
    for idx in range(ATO_FAILURE_COUNT):
        yield _build_trace_bundle(
            ts=vip_start + datetime.timedelta(seconds=idx * 2),
            trace_id=f"asla-ato-fail-{idx + 1:04d}",
            project_id=project_id,
            spanner_instance_id=spanner_instance_id,
            spanner_database_id=spanner_database_id,
            severity="WARNING",
            event_type="AUTH_FAILURE",
            attack_category="ATO_CREDENTIAL_STUFFING",
            http_method="POST",
            request_path="/api/auth/login",
            query_string=None,
            http_status=401,
            client_ip=ATO_ATTACKER_IP,
            geo_country="NL",
            user_agent=ATO_USER_AGENT,
            session_user_id=None,
            target_user_id=ATO_TARGET_USER_ID,
            resource_owner_id=ATO_TARGET_USER_ID,
            is_cross_account_access=False,
            target_order_id=None,
            error_message="Invalid password",
            spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
            sql_text=(
                "SELECT user_id, email, password_hash, loyalty_tier "
                "FROM users WHERE email = @email"
            ),
            status_code=0,
            status_message=None,
            rows_returned=1,
            latency_ms=13.8,
            response_size_bytes=210,
        )

    # Threshold alert event at failure #20+
    yield _build_trace_bundle(
        ts=vip_start + datetime.timedelta(seconds=41),
        trace_id="asla-ato-alert-0001",
        project_id=project_id,
        spanner_instance_id=spanner_instance_id,
        spanner_database_id=spanner_database_id,
        severity="ERROR",
        event_type="CREDENTIAL_STUFFING_DETECTED",
        attack_category="ATO_CREDENTIAL_STUFFING",
        http_method="POST",
        request_path="/api/auth/login",
        query_string=None,
        http_status=401,
        client_ip=ATO_ATTACKER_IP,
        geo_country="NL",
        user_agent=ATO_USER_AGENT,
        session_user_id=None,
        target_user_id=ATO_TARGET_USER_ID,
        resource_owner_id=ATO_TARGET_USER_ID,
        is_cross_account_access=False,
        target_order_id=None,
        error_message=">= 20 failed logins from 185.220.101.42 within 120s",
        spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
        sql_text=(
            "SELECT user_id, email, password_hash, loyalty_tier "
            "FROM users WHERE email = @email"
        ),
        status_code=0,
        status_message=None,
        rows_returned=1,
        latency_ms=15.1,
        response_size_bytes=248,
    )

    # Successful VIP login after 38 failures
    success_ts = vip_start + datetime.timedelta(
        seconds=ATO_FAILURE_COUNT * 2 + 5
    )
    yield _build_trace_bundle(
        ts=success_ts,
        trace_id="asla-ato-success-0001",
        project_id=project_id,
        spanner_instance_id=spanner_instance_id,
        spanner_database_id=spanner_database_id,
        severity="WARNING",
        event_type="AUTH_SUCCESS",
        attack_category="ATO_CREDENTIAL_STUFFING",
        http_method="POST",
        request_path="/api/auth/login",
        query_string=None,
        http_status=200,
        client_ip=ATO_ATTACKER_IP,
        geo_country="NL",
        user_agent=ATO_USER_AGENT,
        session_user_id=ATO_TARGET_USER_ID,
        target_user_id=ATO_TARGET_USER_ID,
        resource_owner_id=ATO_TARGET_USER_ID,
        is_cross_account_access=False,
        target_order_id=None,
        error_message=None,
        spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
        sql_text=(
            "SELECT user_id, email, password_hash, loyalty_tier "
            "FROM users WHERE email = @email"
        ),
        status_code=0,
        status_message=None,
        rows_returned=1,
        latency_ms=16.2,
        response_size_bytes=420,
    )

    # Immediate sensitive profile takeover DML in Cloud Spanner
    yield _build_trace_bundle(
        ts=success_ts + datetime.timedelta(seconds=28),
        trace_id="asla-ato-profile-0001",
        project_id=project_id,
        spanner_instance_id=spanner_instance_id,
        spanner_database_id=spanner_database_id,
        severity="CRITICAL",
        event_type="SENSITIVE_PROFILE_CHANGE",
        attack_category="ATO_CREDENTIAL_STUFFING",
        http_method="POST",
        request_path="/api/account/profile",
        query_string=None,
        http_status=200,
        client_ip=ATO_ATTACKER_IP,
        geo_country="NL",
        user_agent=ATO_USER_AGENT,
        session_user_id=ATO_TARGET_USER_ID,
        target_user_id=ATO_TARGET_USER_ID,
        resource_owner_id=ATO_TARGET_USER_ID,
        is_cross_account_access=False,
        target_order_id=None,
        error_message=None,
        spanner_method="google.spanner.v1.Spanner.ExecuteSql",
        sql_text=(
            "UPDATE users SET email = 'attacker-drop@evil-proxy.example', "
            "street_address = '999 Mule Warehouse Way', "
            "updated_at = CURRENT_TIMESTAMP() "
            "WHERE user_id = 3072"
        ),
        status_code=0,
        status_message=None,
        rows_returned=1,
        latency_ms=29.4,
        response_size_bytes=390,
    )


def _iter_idor_campaign(
    now: datetime.datetime,
    project_id: str,
    spanner_instance_id: str,
    spanner_database_id: str,
) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """Generates Scenario 1.3 IDOR scraping traces (94 traces, 42 victims)."""
    base_ts = now - datetime.timedelta(days=1, hours=7)
    victim_pool = list(range(1002, 1042)) + [2048, 3072]
    assert len(victim_pool) == IDOR_DISTINCT_VICTIMS

    # 54 unauthorized ORDER_ACCESS calls across orders 90107..90160
    for idx in range(IDOR_ORDER_SCRAPE_COUNT):
        order_id = 90107 + idx
        owner_id = victim_pool[idx % len(victim_pool)]
        yield _build_trace_bundle(
            ts=base_ts + datetime.timedelta(seconds=idx * 2),
            trace_id=f"asla-idor-ord-{idx + 1:04d}",
            project_id=project_id,
            spanner_instance_id=spanner_instance_id,
            spanner_database_id=spanner_database_id,
            severity="WARNING",
            event_type="ORDER_ACCESS",
            attack_category="BROKEN_ACCESS_CONTROL_IDOR",
            http_method="GET",
            request_path=f"/api/orders/{order_id}",
            query_string="mode=vuln",
            http_status=200,
            client_ip=IDOR_ATTACKER_IP,
            geo_country="US",
            user_agent=IDOR_USER_AGENT,
            session_user_id=IDOR_SESSION_USER_ID,
            target_user_id=owner_id,
            resource_owner_id=owner_id,
            is_cross_account_access=True,
            target_order_id=order_id,
            error_message=None,
            spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
            sql_text=(
                "SELECT order_id, user_id, status, order_total, "
                f"shipping_address FROM orders WHERE order_id = {order_id}"
            ),
            status_code=0,
            status_message=None,
            rows_returned=1,
            latency_ms=11.4,
            response_size_bytes=640,
        )

    # 40 unauthorized PII_RECORD_ACCESS calls across 40 of the 42 victims
    pii_start = base_ts + datetime.timedelta(seconds=130)
    for idx in range(IDOR_PII_SCRAPE_COUNT):
        owner_id = victim_pool[idx]
        yield _build_trace_bundle(
            ts=pii_start + datetime.timedelta(seconds=idx * 2),
            trace_id=f"asla-idor-pii-{idx + 1:04d}",
            project_id=project_id,
            spanner_instance_id=spanner_instance_id,
            spanner_database_id=spanner_database_id,
            severity="ERROR",
            event_type="PII_RECORD_ACCESS",
            attack_category="BROKEN_ACCESS_CONTROL_IDOR",
            http_method="GET",
            request_path=f"/api/users/{owner_id}/pii",
            query_string="mode=vuln",
            http_status=200,
            client_ip=IDOR_ATTACKER_IP,
            geo_country="US",
            user_agent=IDOR_USER_AGENT,
            session_user_id=IDOR_SESSION_USER_ID,
            target_user_id=owner_id,
            resource_owner_id=owner_id,
            is_cross_account_access=True,
            target_order_id=None,
            error_message=None,
            spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
            sql_text=(
                "SELECT user_id, email, street_address, ssn_last4, "
                f"loyalty_tier FROM users WHERE user_id = {owner_id}"
            ),
            status_code=0,
            status_message=None,
            rows_returned=1,
            latency_ms=10.8,
            response_size_bytes=520,
        )


def _iter_baseline_traffic(
    now: datetime.datetime,
    project_id: str,
    spanner_instance_id: str,
    spanner_database_id: str,
    baseline_traces: int,
) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """Generates deterministic normal traffic over 30 trailing days."""
    rng = random.Random(SEED_VALUE)
    search_terms = [
        "jacket",
        "pullover",
        "shoes",
        "jeans",
        "sunglasses",
        "shirt",
        "blazer",
        "beanie",
    ]
    browsers = [
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/130.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0",
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Safari/604.1",
    ]
    countries = ["US", "US", "US", "KR", "GB", "CA", "JP"]
    benign_ips = [f"203.0.113.{octet}" for octet in range(10, 90)]

    window_seconds = 30 * 24 * 3600
    for idx in range(baseline_traces):
        age_sec = rng.randint(60, window_seconds - 60)
        ts = now - datetime.timedelta(seconds=age_sec)
        client_ip = benign_ips[idx % len(benign_ips)]
        country = countries[idx % len(countries)]
        ua = browsers[idx % len(browsers)]
        uid = 1002 + (idx % 48)
        bucket = idx % 10

        if bucket < 5:
            term = search_terms[idx % len(search_terms)]
            yield _build_trace_bundle(
                ts=ts,
                trace_id=f"asla-base-{idx + 1:06d}",
                project_id=project_id,
                spanner_instance_id=spanner_instance_id,
                spanner_database_id=spanner_database_id,
                severity="INFO",
                event_type="PRODUCT_SEARCH",
                attack_category="BENIGN",
                http_method="GET",
                request_path="/api/products/search",
                query_string=f"q={term}",
                http_status=200,
                client_ip=client_ip,
                geo_country=country,
                user_agent=ua,
                session_user_id=uid,
                target_user_id=None,
                resource_owner_id=None,
                is_cross_account_access=False,
                target_order_id=None,
                error_message=None,
                spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
                sql_text=(
                    "SELECT product_id, name, category, brand, retail_price, "
                    "department, sku FROM products "
                    "WHERE LOWER(name) LIKE @q"
                ),
                status_code=0,
                status_message=None,
                rows_returned=rng.randint(1, 6),
                latency_ms=rng.uniform(8.0, 26.0),
                response_size_bytes=rng.randint(800, 2400),
            )
        elif bucket < 8:
            order_id = 90107 + (idx % 40)
            yield _build_trace_bundle(
                ts=ts,
                trace_id=f"asla-base-{idx + 1:06d}",
                project_id=project_id,
                spanner_instance_id=spanner_instance_id,
                spanner_database_id=spanner_database_id,
                severity="INFO",
                event_type="ORDER_ACCESS",
                attack_category="BENIGN",
                http_method="GET",
                request_path=f"/api/orders/{order_id}",
                query_string=None,
                http_status=200,
                client_ip=client_ip,
                geo_country=country,
                user_agent=ua,
                session_user_id=uid,
                target_user_id=uid,
                resource_owner_id=uid,
                is_cross_account_access=False,
                target_order_id=order_id,
                error_message=None,
                spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
                sql_text=(
                    "SELECT order_id, user_id, status, order_total, "
                    "shipping_address FROM orders WHERE order_id = @order_id"
                ),
                status_code=0,
                status_message=None,
                rows_returned=1,
                latency_ms=rng.uniform(7.0, 19.0),
                response_size_bytes=580,
            )
        elif bucket == 8:
            yield _build_trace_bundle(
                ts=ts,
                trace_id=f"asla-base-{idx + 1:06d}",
                project_id=project_id,
                spanner_instance_id=spanner_instance_id,
                spanner_database_id=spanner_database_id,
                severity="INFO",
                event_type="AUTH_SUCCESS",
                attack_category="BENIGN",
                http_method="POST",
                request_path="/api/auth/login",
                query_string=None,
                http_status=200,
                client_ip=client_ip,
                geo_country=country,
                user_agent=ua,
                session_user_id=uid,
                target_user_id=uid,
                resource_owner_id=uid,
                is_cross_account_access=False,
                target_order_id=None,
                error_message=None,
                spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
                sql_text=(
                    "SELECT user_id, email, password_hash, loyalty_tier "
                    "FROM users WHERE email = @email"
                ),
                status_code=0,
                status_message=None,
                rows_returned=1,
                latency_ms=rng.uniform(9.0, 22.0),
                response_size_bytes=360,
            )
        else:
            is_typo = (idx // 10) % 30 == 0
            yield _build_trace_bundle(
                ts=ts,
                trace_id=f"asla-base-{idx + 1:06d}",
                project_id=project_id,
                spanner_instance_id=spanner_instance_id,
                spanner_database_id=spanner_database_id,
                severity="WARNING" if is_typo else "INFO",
                event_type="AUTH_FAILURE" if is_typo else "PII_RECORD_ACCESS",
                attack_category="BENIGN",
                http_method="POST" if is_typo else "GET",
                request_path=(
                    "/api/auth/login" if is_typo else f"/api/users/{uid}/pii"
                ),
                query_string=None,
                http_status=401 if is_typo else 200,
                client_ip=client_ip,
                geo_country=country,
                user_agent=ua,
                session_user_id=None if is_typo else uid,
                target_user_id=uid,
                resource_owner_id=uid,
                is_cross_account_access=False,
                target_order_id=None,
                error_message="Invalid password" if is_typo else None,
                spanner_method="google.spanner.v1.Spanner.ExecuteStreamingSql",
                sql_text=(
                    "SELECT user_id, email, password_hash, loyalty_tier "
                    "FROM users WHERE email = @email"
                    if is_typo
                    else "SELECT user_id, email, street_address, ssn_last4, "
                    "loyalty_tier FROM users WHERE user_id = @user_id"
                ),
                status_code=0,
                status_message=None,
                rows_returned=1,
                latency_ms=rng.uniform(8.0, 20.0),
                response_size_bytes=210 if is_typo else 490,
            )


def iter_historical_log_triples(
    *,
    project_id: str,
    spanner_instance_id: str = "asla-spanner-instance",
    spanner_database_id: str = "thelook-sec-db",
    baseline_traces: int = DEFAULT_BASELINE_TRACES,
    now_utc: datetime.datetime | None = None,
) -> Iterator[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """Yields all correlated (app, http, spanner) rows with 1:1 trace_id."""
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    yield from _iter_baseline_traffic(
        now,
        project_id,
        spanner_instance_id,
        spanner_database_id,
        baseline_traces,
    )
    yield from _iter_sqli_campaign(
        now, project_id, spanner_instance_id, spanner_database_id
    )
    yield from _iter_ato_campaign(
        now, project_id, spanner_instance_id, spanner_database_id
    )
    yield from _iter_idor_campaign(
        now, project_id, spanner_instance_id, spanner_database_id
    )


def write_ndjson_files(
    output_dir: Path,
    *,
    project_id: str,
    spanner_instance_id: str = "asla-spanner-instance",
    spanner_database_id: str = "thelook-sec-db",
    baseline_traces: int = DEFAULT_BASELINE_TRACES,
    now_utc: datetime.datetime | None = None,
) -> dict[str, int]:
    """Streams correlated historical logs into three NDJSON temp files."""
    app_path = output_dir / "app_security_events.ndjson"
    http_path = output_dir / "http_request_logs.ndjson"
    spanner_path = output_dir / "spanner_data_access_logs.ndjson"

    count = 0
    with (
        app_path.open("w", encoding="utf-8") as app_f,
        http_path.open("w", encoding="utf-8") as http_f,
        spanner_path.open("w", encoding="utf-8") as spanner_f,
    ):
        for app_row, http_row, spanner_row in iter_historical_log_triples(
            project_id=project_id,
            spanner_instance_id=spanner_instance_id,
            spanner_database_id=spanner_database_id,
            baseline_traces=baseline_traces,
            now_utc=now_utc,
        ):
            app_f.write(json.dumps(app_row, separators=(",", ":")) + "\n")
            http_f.write(json.dumps(http_row, separators=(",", ":")) + "\n")
            spanner_f.write(
                json.dumps(spanner_row, separators=(",", ":")) + "\n"
            )
            count += 1

    return {
        "app_security_events": count,
        "http_request_logs": count,
        "spanner_data_access_logs": count,
        "total_rows": count * 3,
    }


def seed_bigquery_logs(
    project_id: str | None = None,
    dataset_id: str | None = None,
    location: str | None = None,
    spanner_instance_id: str | None = None,
    spanner_database_id: str | None = None,
    baseline_traces: int = DEFAULT_BASELINE_TRACES,
) -> dict[str, int]:
    """Batch-loads 30 days of historical logs into BigQuery."""
    # pylint: disable=import-outside-toplevel
    from google.cloud import bigquery

    proj = project_id or os.getenv("GCP_PROJECT_ID", "")
    ds = dataset_id or os.getenv("BIGQUERY_DATASET_ID", "asla_security_logs")
    loc = location or os.getenv("GCP_REGION", "us-central1")
    sp_inst = spanner_instance_id or os.getenv(
        "SPANNER_INSTANCE_ID", "asla-spanner-instance"
    )
    sp_db = spanner_database_id or os.getenv(
        "SPANNER_DATABASE_ID", "thelook-sec-db"
    )

    client = bigquery.Client(project=proj or None, location=loc)

    with tempfile.TemporaryDirectory(prefix="asla_bq_seed_") as tmp:
        tmp_dir = Path(tmp)
        counts = write_ndjson_files(
            tmp_dir,
            project_id=proj or client.project,
            spanner_instance_id=sp_inst,
            spanner_database_id=sp_db,
            baseline_traces=baseline_traces,
        )

        tables = [
            "app_security_events",
            "http_request_logs",
            "spanner_data_access_logs",
        ]
        for table_name in tables:
            table_ref = f"{proj or client.project}.{ds}.{table_name}"
            job_config = bigquery.LoadJobConfig(
                source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
                write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            )
            ndjson_path = tmp_dir / f"{table_name}.ndjson"
            with ndjson_path.open("rb") as handle:
                load_job = client.load_table_from_file(
                    handle, table_ref, job_config=job_config, location=loc
                )
            load_job.result()

    return counts
