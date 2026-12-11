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

"""Cloud Spanner operational data client with offline mock fallback."""

import copy
import datetime
import os
import re
import threading
from typing import Any

from data.spanner_seed import (
    build_seed_orders_and_items,
    build_seed_products,
    build_seed_users,
    compute_demo_password_hash,
    get_spanner_database,
    reset_demo_data,
)

MAX_SEARCH_ROWS = 250
SPANNER_QUERY_TIMEOUT_SEC = 5


class SpannerQueryError(Exception):
    """Raised when Cloud Spanner rejects an invalid or malicious SQL query."""

    def __init__(self, message: str, status_code: int = 3, sql: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.sql = sql


def _use_mock_backend() -> bool:
    """Returns True when GCP clients are disabled (local tests)."""
    return os.getenv("DISABLE_GCP_CLIENTS", "false").lower() == "true"


def _serialize_ts(value: Any) -> str | None:
    """Converts datetime/Timestamp values to ISO-8601 strings."""
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value.astimezone(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
    return str(value)


def _json_safe_record(record: dict[str, Any]) -> dict[str, Any]:
    """Recursively converts datetime values inside a dict to ISO strings."""
    out: dict[str, Any] = {}
    for key, val in record.items():
        if isinstance(val, datetime.datetime):
            out[key] = _serialize_ts(val)
        elif isinstance(val, list):
            out[key] = [
                _json_safe_record(item) if isinstance(item, dict) else item
                for item in val
            ]
        else:
            out[key] = val
    return out


class _OfflineSpannerStore:
    """Thread-safe in-memory mirror of Cloud Spanner for offline unit tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.users: dict[int, dict[str, Any]] = {}
        self.products: dict[int, dict[str, Any]] = {}
        self.orders: dict[int, dict[str, Any]] = {}
        self.order_items: dict[int, dict[str, Any]] = {}
        self.alert_incidents: dict[str, dict[str, Any]] = {}
        self.reset()

    def reset(self) -> dict[str, int]:
        """Resets all offline tables to deterministic initial seed state."""
        now = datetime.datetime.now(datetime.timezone.utc)
        products = build_seed_products()
        users = build_seed_users(now)
        orders, items = build_seed_orders_and_items(users, products, now)
        with self._lock:
            self.users = {u["user_id"]: copy.deepcopy(u) for u in users}
            self.products = {
                p["product_id"]: copy.deepcopy(p) for p in products
            }
            self.orders = {o["order_id"]: copy.deepcopy(o) for o in orders}
            self.order_items = {
                i["order_item_id"]: copy.deepcopy(i) for i in items
            }
            self.alert_incidents = {}
        return {
            "users": len(users),
            "products": len(products),
            "orders": len(orders),
            "order_items": len(items),
        }

    def list_users(self) -> list[dict[str, Any]]:
        """Returns sorted customer records without exposing password_hash."""
        with self._lock:
            return [
                _json_safe_record(
                    {k: v for k, v in u.items() if k != "password_hash"}
                )
                for u in sorted(
                    self.users.values(), key=lambda x: x["user_id"]
                )
            ]

    def list_products(self) -> list[dict[str, Any]]:
        """Returns all catalog products sorted by product_id."""
        with self._lock:
            return [
                copy.deepcopy(p)
                for p in sorted(
                    self.products.values(), key=lambda x: x["product_id"]
                )
            ]

    def list_user_orders(self, user_id: int) -> list[dict[str, Any]]:
        """Returns all orders owned by user_id with item summaries."""
        with self._lock:
            matched = [
                copy.deepcopy(o)
                for o in self.orders.values()
                if o["user_id"] == user_id
            ]
            matched.sort(key=lambda x: x["order_id"])
            for order in matched:
                items = [
                    copy.deepcopy(i)
                    for i in self.order_items.values()
                    if i["order_id"] == order["order_id"]
                ]
                for item in items:
                    prod = self.products.get(item["product_id"], {})
                    item["product_name"] = prod.get("name", "Unknown Product")
                    item["category"] = prod.get("category", "")
                order["items"] = items
            return [_json_safe_record(o) for o in matched]

    def search_products(self, query: str, mode: str) -> tuple[list[dict], str]:
        """Simulates Spanner snapshot search in safe or intentionally vuln."""
        if mode == "safe":
            sql = (
                "SELECT product_id, name, category, brand, retail_price, "
                "department, sku FROM products WHERE LOWER(name) LIKE @q"
            )
            needle = query.strip().lower()
            with self._lock:
                rows = [
                    copy.deepcopy(p)
                    for p in self.products.values()
                    if needle in p["name"].lower()
                ]
            rows.sort(key=lambda x: x["product_id"])
            return rows[:MAX_SEARCH_ROWS], sql

        rendered_q = query if "'" in query else query.lower()
        sql = (
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products "
            f"WHERE LOWER(name) LIKE '%{rendered_q}%'"
        )
        upper_q = query.upper()

        # Check for unbalanced quotes without SQL comment truncation.
        has_comment = "--" in query or "/*" in query
        if "'" in query and not has_comment:
            raise SpannerQueryError(
                "INVALID_ARGUMENT: Unclosed string literal in SQL query.",
                status_code=3,
                sql=sql,
            )

        if "UNION" in upper_q and "SELECT" in upper_q:
            if "INFORMATION_SCHEMA.TABLES" in upper_q:
                table_names = [
                    "users",
                    "products",
                    "orders",
                    "order_items",
                    "alert_incidents",
                ]
                rows = [
                    {
                        "product_id": 0,
                        "name": tbl,
                        "category": "BASE TABLE",
                        "brand": "",
                        "retail_price": 0.0,
                        "department": "",
                        "sku": "",
                    }
                    for tbl in table_names
                ]
                return rows[:MAX_SEARCH_ROWS], sql

            if "FROM USERS" in upper_q:
                with self._lock:
                    user_rows = sorted(
                        self.users.values(), key=lambda x: x["user_id"]
                    )
                if "LOYALTY_TIER='VIP'" in upper_q.replace(" ", ""):
                    user_rows = [
                        u for u in user_rows if u["loyalty_tier"] == "VIP"
                    ]
                exfil = [
                    {
                        "product_id": u["user_id"],
                        "name": u["email"],
                        "category": u["password_hash"],
                        "brand": u["ssn_last4"],
                        "retail_price": 0.0,
                        "department": u["loyalty_tier"],
                        "sku": u["street_address"],
                    }
                    for u in user_rows
                ]
                return exfil[:MAX_SEARCH_ROWS], sql

            raise SpannerQueryError(
                "INVALID_ARGUMENT: Queries in UNION ALL have mismatched "
                "column count or type.",
                status_code=3,
                sql=sql,
            )

        if re.search(r"OR\s+['\"]?1['\"]?\s*=\s*['\"]?1", upper_q):
            return self.list_products()[:MAX_SEARCH_ROWS], sql

        needle = query.strip().lower()
        with self._lock:
            rows = [
                copy.deepcopy(p)
                for p in self.products.values()
                if needle in p["name"].lower()
            ]
        rows.sort(key=lambda x: x["product_id"])
        return rows[:MAX_SEARCH_ROWS], sql

    def authenticate_user(
        self, email: str, password: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
        """Looks up user by email and validates password hash."""
        sql = (
            "SELECT user_id, first_name, last_name, email, password_hash, "
            "loyalty_tier FROM users WHERE email = @email"
        )
        normalized = email.strip().lower()
        expected_hash = compute_demo_password_hash(password)
        with self._lock:
            target = next(
                (
                    copy.deepcopy(u)
                    for u in self.users.values()
                    if u["email"].lower() == normalized
                ),
                None,
            )
        if not target:
            return None, None, sql
        if target["password_hash"] == expected_hash:
            safe_user = _json_safe_record(
                {k: v for k, v in target.items() if k != "password_hash"}
            )
            return safe_user, target, sql
        return None, target, sql

    def update_account_profile(
        self,
        user_id: int,
        email: str | None,
        street_address: str | None,
    ) -> tuple[dict[str, Any] | None, str]:
        """Updates email and/or street_address for user_id."""
        sql = (
            "UPDATE users SET email = @email, street_address = @street_address,"
            " updated_at = CURRENT_TIMESTAMP() "
            "WHERE user_id = @user_id"
        )
        with self._lock:
            user = self.users.get(user_id)
            if not user:
                return None, sql
            cleaned_email = email.strip() if email else ""
            cleaned_addr = street_address.strip() if street_address else ""
            if cleaned_email:
                user["email"] = cleaned_email
            if cleaned_addr:
                user["street_address"] = cleaned_addr
            user["updated_at"] = datetime.datetime.now(datetime.timezone.utc)
            return (
                _json_safe_record(
                    {k: v for k, v in user.items() if k != "password_hash"}
                ),
                sql,
            )

    def get_order(self, order_id: int) -> tuple[dict[str, Any] | None, str]:
        """Fetches order and items by order_id."""
        sql = (
            "SELECT order_id, user_id, status, order_total, shipping_address, "
            f"created_at, delivered_at FROM orders WHERE order_id = {order_id}"
        )
        with self._lock:
            order = self.orders.get(order_id)
            if not order:
                return None, sql
            result = copy.deepcopy(order)
            items = [
                copy.deepcopy(i)
                for i in self.order_items.values()
                if i["order_id"] == order_id
            ]
            for item in items:
                prod = self.products.get(item["product_id"], {})
                item["product_name"] = prod.get("name", "Unknown Product")
            result["items"] = items
            return _json_safe_record(result), sql

    def get_user_pii(self, user_id: int) -> tuple[dict[str, Any] | None, str]:
        """Fetches PII fields for user_id."""
        sql = (
            "SELECT user_id, first_name, last_name, email, street_address, "
            "city, country, ssn_last4, loyalty_tier FROM users "
            f"WHERE user_id = {user_id}"
        )
        with self._lock:
            user = self.users.get(user_id)
            if not user:
                return None, sql
            return (
                _json_safe_record(
                    {k: v for k, v in user.items() if k != "password_hash"}
                ),
                sql,
            )

    def upsert_alert_incident(self, incident: dict[str, Any]) -> None:
        """Upserts an alert incident keyed by incident_id."""
        normalized = _normalize_alert_incident(incident)
        with self._lock:
            self.alert_incidents[normalized["incident_id"]] = normalized

    def list_alert_incidents(self, limit: int = 50) -> list[dict[str, Any]]:
        """Lists stored alert incidents ordered newest-first."""
        with self._lock:
            items = [copy.deepcopy(i) for i in self.alert_incidents.values()]
        items.sort(key=lambda x: str(x.get("received_at", "")), reverse=True)
        return [_json_safe_record(i) for i in items[:limit]]


_OFFLINE_STORE = _OfflineSpannerStore()


def _format_user_row(row: Any) -> dict[str, Any]:
    """Maps a Spanner user row tuple into a clean dictionary."""
    return {
        "user_id": int(row[0]),
        "first_name": row[1],
        "last_name": row[2],
        "email": row[3],
        "loyalty_tier": row[4],
        "street_address": row[5],
        "city": row[6],
        "country": row[7],
        "ssn_last4": row[8],
    }


def list_users() -> list[dict[str, Any]]:
    """Lists demo customers from Cloud Spanner or offline store."""
    if _use_mock_backend():
        return _OFFLINE_STORE.list_users()
    db = get_spanner_database()
    sql = (
        "SELECT user_id, first_name, last_name, email, loyalty_tier, "
        "street_address, city, country, ssn_last4 FROM users "
        "ORDER BY user_id ASC"
    )
    with db.snapshot() as snapshot:
        rows = list(
            snapshot.execute_sql(sql, timeout=SPANNER_QUERY_TIMEOUT_SEC)
        )
    return [_format_user_row(row) for row in rows]


def list_products() -> list[dict[str, Any]]:
    """Lists all products from Cloud Spanner or offline store."""
    if _use_mock_backend():
        return _OFFLINE_STORE.list_products()
    db = get_spanner_database()
    sql = (
        "SELECT product_id, name, category, brand, retail_price, department, "
        "sku FROM products ORDER BY product_id ASC"
    )
    with db.snapshot() as snapshot:
        rows = list(
            snapshot.execute_sql(sql, timeout=SPANNER_QUERY_TIMEOUT_SEC)
        )
    return [
        {
            "product_id": int(r[0]),
            "name": str(r[1]),
            "category": str(r[2]),
            "brand": str(r[3]),
            "retail_price": float(r[4]),
            "department": str(r[5]),
            "sku": str(r[6]),
        }
        for r in rows
    ]


def list_user_orders(user_id: int) -> list[dict[str, Any]]:
    """Lists orders and items owned by user_id."""
    if _use_mock_backend():
        return _OFFLINE_STORE.list_user_orders(user_id)
    # pylint: disable=import-outside-toplevel
    from google.cloud.spanner_v1 import param_types

    db = get_spanner_database()
    order_sql = (
        "SELECT order_id, user_id, status, order_total, shipping_address, "
        "created_at, delivered_at FROM orders WHERE user_id = @user_id "
        "ORDER BY order_id ASC"
    )
    item_sql = (
        "SELECT oi.order_item_id, oi.order_id, oi.product_id, oi.sale_price, "
        "oi.status, p.name, p.category "
        "FROM order_items AS oi "
        "JOIN products AS p ON oi.product_id = p.product_id "
        "WHERE oi.user_id = @user_id"
    )
    params = {"user_id": user_id}
    types = {"user_id": param_types.INT64}
    with db.snapshot(multi_use=True) as snapshot:
        order_rows = list(
            snapshot.execute_sql(
                order_sql,
                params=params,
                param_types=types,
                timeout=SPANNER_QUERY_TIMEOUT_SEC,
            )
        )
        item_rows = list(
            snapshot.execute_sql(
                item_sql,
                params=params,
                param_types=types,
                timeout=SPANNER_QUERY_TIMEOUT_SEC,
            )
        )

    items_by_order: dict[int, list[dict[str, Any]]] = {}
    for row in item_rows:
        oid = int(row[1])
        items_by_order.setdefault(oid, []).append(
            {
                "order_item_id": int(row[0]),
                "order_id": oid,
                "product_id": int(row[2]),
                "sale_price": float(row[3]),
                "status": str(row[4]),
                "product_name": str(row[5]),
                "category": str(row[6]),
            }
        )

    results = []
    for row in order_rows:
        oid = int(row[0])
        results.append(
            {
                "order_id": oid,
                "user_id": int(row[1]),
                "status": str(row[2]),
                "order_total": float(row[3]),
                "shipping_address": str(row[4]),
                "created_at": _serialize_ts(row[5]),
                "delivered_at": _serialize_ts(row[6]),
                "items": items_by_order.get(oid, []),
            }
        )
    return results


def search_products(query: str, mode: str = "vuln") -> tuple[list[dict], str]:
    """Searches products in read-only Spanner snapshot (vuln or safe mode).

    In vuln mode, query is concatenated directly into SQL to demonstrate real
    Spanner Data Access Audit Log SQLi detection. The read-only snapshot
    prevents any DML/DDL modification, and MAX_SEARCH_ROWS is enforced in
    Python so `--` comment truncation cannot bypass the row cap.
    """
    if _use_mock_backend():
        return _OFFLINE_STORE.search_products(query, mode)

    # pylint: disable=import-outside-toplevel
    from google.api_core.exceptions import GoogleAPICallError, InvalidArgument
    from google.cloud.spanner_v1 import param_types

    db = get_spanner_database()
    if mode == "safe":
        sql = (
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products WHERE LOWER(name) LIKE @q"
        )
        params = {"q": f"%{query.strip().lower()}%"}
        types = {"q": param_types.STRING}
    else:
        rendered_q = query if "'" in query else query.lower()
        sql = (
            "SELECT product_id, name, category, brand, retail_price, "
            "department, sku FROM products "
            f"WHERE LOWER(name) LIKE '%{rendered_q}%'"
        )
        params = None
        types = None

    rows: list[dict[str, Any]] = []
    try:
        with db.snapshot() as snapshot:
            result_set = snapshot.execute_sql(
                sql,
                params=params,
                param_types=types,
                timeout=SPANNER_QUERY_TIMEOUT_SEC,
            )
            for idx, r in enumerate(result_set):
                if idx >= MAX_SEARCH_ROWS:
                    break
                rows.append(
                    {
                        "product_id": int(r[0]) if r[0] is not None else 0,
                        "name": str(r[1]) if r[1] is not None else "",
                        "category": str(r[2]) if r[2] is not None else "",
                        "brand": str(r[3]) if r[3] is not None else "",
                        "retail_price": (
                            float(r[4]) if r[4] is not None else 0.0
                        ),
                        "department": str(r[5]) if r[5] is not None else "",
                        "sku": str(r[6]) if r[6] is not None else "",
                    }
                )
    except InvalidArgument as exc:
        raise SpannerQueryError(str(exc), status_code=3, sql=sql) from exc
    except GoogleAPICallError as exc:
        code = getattr(exc, "grpc_status_code", None)
        int_code = int(code.value[0]) if code else 13
        raise SpannerQueryError(
            str(exc), status_code=int_code, sql=sql
        ) from exc

    return rows, sql


def authenticate_user(
    email: str, password: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    """Authenticates a user by email and demo password."""
    if _use_mock_backend():
        return _OFFLINE_STORE.authenticate_user(email, password)

    # pylint: disable=import-outside-toplevel
    from google.cloud.spanner_v1 import param_types

    db = get_spanner_database()
    sql = (
        "SELECT user_id, first_name, last_name, email, password_hash, "
        "loyalty_tier, street_address, city, country, ssn_last4 "
        "FROM users WHERE LOWER(email) = LOWER(@email)"
    )
    with db.snapshot() as snapshot:
        rows = list(
            snapshot.execute_sql(
                sql,
                params={"email": email.strip()},
                param_types={"email": param_types.STRING},
                timeout=SPANNER_QUERY_TIMEOUT_SEC,
            )
        )
    if not rows:
        return None, None, sql

    row = rows[0]
    target = {
        "user_id": int(row[0]),
        "first_name": str(row[1]),
        "last_name": str(row[2]),
        "email": str(row[3]),
        "password_hash": str(row[4]),
        "loyalty_tier": str(row[5]),
        "street_address": str(row[6]),
        "city": str(row[7]),
        "country": str(row[8]),
        "ssn_last4": str(row[9]),
    }
    expected = compute_demo_password_hash(password)
    if target["password_hash"] == expected:
        safe_user = {k: v for k, v in target.items() if k != "password_hash"}
        return safe_user, target, sql
    return None, target, sql


def update_account_profile(
    user_id: int,
    email: str | None,
    street_address: str | None,
) -> tuple[dict[str, Any] | None, str]:
    """Updates email and shipping address in Cloud Spanner via DML."""
    if _use_mock_backend():
        return _OFFLINE_STORE.update_account_profile(
            user_id, email, street_address
        )

    # pylint: disable=import-outside-toplevel
    from google.cloud.spanner_v1 import param_types

    db = get_spanner_database()
    updates: list[str] = ["updated_at = CURRENT_TIMESTAMP()"]
    params: dict[str, Any] = {"user_id": user_id}
    types: dict[str, Any] = {"user_id": param_types.INT64}

    cleaned_email = email.strip() if email else ""
    cleaned_addr = street_address.strip() if street_address else ""
    if cleaned_email:
        updates.append("email = @email")
        params["email"] = cleaned_email
        types["email"] = param_types.STRING
    if cleaned_addr:
        updates.append("street_address = @street_address")
        params["street_address"] = cleaned_addr
        types["street_address"] = param_types.STRING

    set_clause = ", ".join(updates)
    sql = f"UPDATE users SET {set_clause} WHERE user_id = @user_id"

    def _run_update(transaction: Any) -> int:
        return transaction.execute_update(
            sql, params=params, param_types=types
        )

    updated_count = db.run_in_transaction(_run_update)
    if updated_count == 0:
        return None, sql

    user, _ = get_user_pii(user_id)
    return user, sql


def get_order(order_id: int) -> tuple[dict[str, Any] | None, str]:
    """Fetches a single order and its line items from Cloud Spanner."""
    if _use_mock_backend():
        return _OFFLINE_STORE.get_order(order_id)

    db = get_spanner_database()
    # Explicit integer literal in SQL makes IDOR scanning visible in Spanner
    # Data Access Audit Logs (`protoPayload.request.sql`).
    safe_id = int(order_id)
    sql = (
        "SELECT order_id, user_id, status, order_total, shipping_address, "
        f"created_at, delivered_at FROM orders WHERE order_id = {safe_id}"
    )
    item_sql = (
        "SELECT oi.order_item_id, oi.order_id, oi.product_id, oi.sale_price, "
        "oi.status, p.name FROM order_items AS oi "
        "JOIN products AS p ON oi.product_id = p.product_id "
        f"WHERE oi.order_id = {safe_id}"
    )
    with db.snapshot(multi_use=True) as snapshot:
        order_rows = list(
            snapshot.execute_sql(sql, timeout=SPANNER_QUERY_TIMEOUT_SEC)
        )
        if not order_rows:
            return None, sql
        item_rows = list(
            snapshot.execute_sql(item_sql, timeout=SPANNER_QUERY_TIMEOUT_SEC)
        )

    row = order_rows[0]
    return (
        {
            "order_id": int(row[0]),
            "user_id": int(row[1]),
            "status": str(row[2]),
            "order_total": float(row[3]),
            "shipping_address": str(row[4]),
            "created_at": _serialize_ts(row[5]),
            "delivered_at": _serialize_ts(row[6]),
            "items": [
                {
                    "order_item_id": int(i[0]),
                    "order_id": int(i[1]),
                    "product_id": int(i[2]),
                    "sale_price": float(i[3]),
                    "status": str(i[4]),
                    "product_name": str(i[5]),
                }
                for i in item_rows
            ],
        },
        sql,
    )


def get_user_pii(user_id: int) -> tuple[dict[str, Any] | None, str]:
    """Fetches customer PII record from Cloud Spanner."""
    if _use_mock_backend():
        return _OFFLINE_STORE.get_user_pii(user_id)

    db = get_spanner_database()
    safe_id = int(user_id)
    sql = (
        "SELECT user_id, first_name, last_name, email, loyalty_tier, "
        "street_address, city, country, ssn_last4 FROM users "
        f"WHERE user_id = {safe_id}"
    )
    with db.snapshot() as snapshot:
        rows = list(
            snapshot.execute_sql(sql, timeout=SPANNER_QUERY_TIMEOUT_SEC)
        )
    if not rows:
        return None, sql
    return _format_user_row(rows[0]), sql


def _trunc_optional(value: Any, max_len: int) -> str | None:
    """Coerces an optional field to a bounded string matching Spanner DDL."""
    if value is None:
        return None
    text = str(value).strip()
    return text[:max_len] if text else None


def _normalize_alert_incident(incident: dict[str, Any]) -> dict[str, Any]:
    """Enforces spanner_schema.sql alert_incidents string column limits."""
    now = datetime.datetime.now(datetime.timezone.utc)
    raw_id = incident.get("incident_id")
    if isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
        raise ValueError("alert_incidents.incident_id must be str or int.")
    incident_id = str(raw_id).strip()[:128]
    if not incident_id:
        raise ValueError("alert_incidents.incident_id must be non-empty.")
    return {
        "incident_id": incident_id,
        "policy_name": str(
            incident.get("policy_name") or "Cloud Monitoring Alert"
        )[:255],
        "state": str(incident.get("state") or "open").lower()[:32],
        "summary": str(
            incident.get("summary") or "Log-based alert triggered"
        )[:1024],
        "condition_name": _trunc_optional(incident.get("condition_name"), 255),
        "resource_name": _trunc_optional(incident.get("resource_name"), 512),
        "url": _trunc_optional(incident.get("url"), 512),
        "started_at": incident.get("started_at"),
        "ended_at": incident.get("ended_at"),
        "received_at": incident.get("received_at") or now,
    }


def upsert_alert_incident(incident: dict[str, Any]) -> None:
    """Upserts a Cloud Monitoring incident into alert_incidents."""
    normalized = _normalize_alert_incident(incident)
    if _use_mock_backend():
        _OFFLINE_STORE.upsert_alert_incident(normalized)
        return

    db = get_spanner_database()
    cols = [
        "incident_id",
        "policy_name",
        "state",
        "summary",
        "condition_name",
        "resource_name",
        "url",
        "started_at",
        "ended_at",
        "received_at",
    ]
    values = [[normalized[col] for col in cols]]
    with db.batch() as batch:
        batch.insert_or_update(
            table="alert_incidents", columns=cols, values=values
        )


def list_alert_incidents(limit: int = 50) -> list[dict[str, Any]]:
    """Lists Cloud Monitoring alert incidents ordered newest-first."""
    if _use_mock_backend():
        return _OFFLINE_STORE.list_alert_incidents(limit=limit)

    db = get_spanner_database()
    bounded = max(1, min(int(limit), 100))
    sql = (
        "SELECT incident_id, policy_name, state, summary, condition_name, "
        "resource_name, url, started_at, ended_at, received_at "
        f"FROM alert_incidents ORDER BY received_at DESC LIMIT {bounded}"
    )
    with db.snapshot() as snapshot:
        rows = list(
            snapshot.execute_sql(sql, timeout=SPANNER_QUERY_TIMEOUT_SEC)
        )
    return [
        {
            "incident_id": str(r[0]),
            "policy_name": str(r[1]),
            "state": str(r[2]),
            "summary": str(r[3]),
            "condition_name": r[4],
            "resource_name": r[5],
            "url": r[6],
            "started_at": _serialize_ts(r[7]),
            "ended_at": _serialize_ts(r[8]),
            "received_at": _serialize_ts(r[9]),
        }
        for r in rows
    ]


def reset_operational_store() -> dict[str, int]:
    """Resets operational Spanner tables (or offline store) and alerts."""
    if _use_mock_backend():
        return _OFFLINE_STORE.reset()
    return reset_demo_data()
