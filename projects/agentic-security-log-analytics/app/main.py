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

"""FastAPI server for /shop, /simulator, and security telemetry endpoints.

All endpoints that invoke synchronous Google Cloud SDK clients (Spanner and
Pub/Sub) are defined as synchronous `def` handlers so FastAPI runs them in its
worker threadpool and never blocks the single-worker asyncio loop while
`async def /api/simulate/{scenario}` dispatches HTTP self-requests.
"""

import collections
import os
import pathlib
import threading
import time
from typing import Any

from app.services.alert_feed import pull_and_sync_alerts
from app.services.attack_runner import (
    resolve_target_base_url,
    run_simulation,
)
from app.services.log_emitter import (
    clear_recent_logs,
    emit_security_event,
    extract_trace_id,
    get_recent_logs,
)
from app.services.spanner_client import (
    SpannerQueryError,
    authenticate_user,
    get_order,
    get_user_pii,
    list_products,
    list_user_orders,
    list_users,
    reset_operational_store,
    search_products,
    update_account_profile,
)
from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

APP_DIR = pathlib.Path(__file__).resolve().parent
FRONTEND_DIR = APP_DIR / "frontend"
STATIC_DIR = FRONTEND_DIR / "static"

ATO_WINDOW_SECONDS = 120.0
ATO_ALERT_THRESHOLD = 20
SAFE_LOGIN_RATE_LIMIT = 5
ATO_ALERT_COOLDOWN_SECONDS = 60.0
MAX_TRACKED_AUTH_IPS = 1024
MAX_INT64 = 9223372036854775807

_AUTH_LOCK = threading.Lock()
_AUTH_FAILURES: dict[str, collections.deque[float]] = {}
_ATO_LAST_ALERTED: dict[str, float] = {}

app = FastAPI(
    title="Agentic Security Log Analytics Lab",
    version="1.0.0",
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class LoginRequest(BaseModel):
    """Payload for POST /api/auth/login."""

    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=255)
    mode: str | None = Field(default=None)


class ProfileUpdateRequest(BaseModel):
    """Payload for POST /api/account/profile."""

    user_id: int = Field(..., ge=1, le=MAX_INT64)
    email: str | None = Field(default=None, max_length=255)
    street_address: str | None = Field(default=None, max_length=255)
    mode: str | None = Field(default=None)


class SimulateRequest(BaseModel):
    """Optional payload for POST /api/simulate/{scenario}."""

    mode: str | None = Field(default=None)


def _resolve_mode(
    request: Request,
    query_or_body_mode: str | None = None,
) -> str:
    """Resolves active security mode (vuln or safe) consistently."""
    raw = (
        query_or_body_mode
        or request.headers.get("X-Security-Mode")
        or "vuln"
    )
    return "safe" if raw.strip().lower() == "safe" else "vuln"


def _resolve_client_ip(request: Request) -> str:
    """Extracts simulated IP header or leftmost X-Forwarded-For client IP."""
    sim_ip = request.headers.get("X-Simulated-Client-Ip", "").strip()
    if sim_ip:
        return sim_ip
    xff = request.headers.get("X-Forwarded-For", "").strip()
    if xff:
        return xff.split(",", 1)[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "127.0.0.1"


def _resolve_geo_country(request: Request) -> str:
    """Extracts optional simulated geo header defaulting to US."""
    return request.headers.get("X-Simulated-Geo", "US").strip().upper() or "US"


def _resolve_session_user_id(request: Request) -> int | None:
    """Parses optional X-Session-User-Id header safely."""
    raw = request.headers.get("X-Session-User-Id", "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _prune_auth_tracking(now: float, cutoff: float) -> None:
    """Evicts expired IP buckets and bounds map size (caller holds lock)."""
    expired_ips = [
        ip for ip, dq in _AUTH_FAILURES.items() if not dq or dq[-1] < cutoff
    ]
    for ip in expired_ips:
        _AUTH_FAILURES.pop(ip, None)

    expired_alerts = [
        ip
        for ip, ts in _ATO_LAST_ALERTED.items()
        if now - ts >= ATO_ALERT_COOLDOWN_SECONDS
    ]
    for ip in expired_alerts:
        _ATO_LAST_ALERTED.pop(ip, None)

    while len(_AUTH_FAILURES) >= MAX_TRACKED_AUTH_IPS:
        oldest_ip = next(iter(_AUTH_FAILURES))
        _AUTH_FAILURES.pop(oldest_ip, None)

    while len(_ATO_LAST_ALERTED) >= MAX_TRACKED_AUTH_IPS:
        oldest_ip = next(iter(_ATO_LAST_ALERTED))
        _ATO_LAST_ALERTED.pop(oldest_ip, None)


def _record_auth_failure(client_ip: str) -> tuple[int, bool]:
    """Tracks per-IP failures in a 120s window and flags stuffing alerts."""
    now = time.monotonic()
    cutoff = now - ATO_WINDOW_SECONDS
    with _AUTH_LOCK:
        if (
            client_ip not in _AUTH_FAILURES
            and len(_AUTH_FAILURES) >= MAX_TRACKED_AUTH_IPS
        ) or len(_ATO_LAST_ALERTED) >= MAX_TRACKED_AUTH_IPS:
            _prune_auth_tracking(now, cutoff)

        bucket = _AUTH_FAILURES.setdefault(client_ip, collections.deque())
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        bucket.append(now)
        count = len(bucket)

        should_alert = False
        if count >= ATO_ALERT_THRESHOLD:
            last_sent = _ATO_LAST_ALERTED.get(client_ip)
            if (
                last_sent is None
                or now - last_sent >= ATO_ALERT_COOLDOWN_SECONDS
            ):
                _ATO_LAST_ALERTED[client_ip] = now
                should_alert = True
        return count, should_alert


def clear_auth_tracking() -> None:
    """Clears in-memory credential-stuffing windows (used on demo reset)."""
    with _AUTH_LOCK:
        _AUTH_FAILURES.clear()
        _ATO_LAST_ALERTED.clear()


def _read_html(filename: str) -> str:
    """Reads a static HTML page from app/frontend."""
    path = FRONTEND_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"Missing UI: {filename}")
    return path.read_text(encoding="utf-8")


@app.get("/", include_in_schema=False)
def root_redirect() -> RedirectResponse:
    """Redirects root requests to UI 1 (/shop)."""
    return RedirectResponse(url="/shop")


@app.get("/shop", response_class=HTMLResponse)
def shop_page() -> HTMLResponse:
    """Serves UI 1: TheLook E-Commerce Storefront."""
    return HTMLResponse(content=_read_html("shop.html"))


@app.get("/simulator", response_class=HTMLResponse)
def simulator_page() -> HTMLResponse:
    """Serves UI 2: Red Team Attack Simulator and Telemetry Console."""
    return HTMLResponse(content=_read_html("simulator.html"))


@app.get("/api/health")
def health_check() -> dict[str, Any]:
    """Lightweight liveness probe."""
    return {
        "status": "ok",
        "service": "asla-web-app",
        "enable_iap": os.getenv("ENABLE_IAP", "false").lower() == "true",
    }


@app.get("/api/config")
def runtime_config() -> dict[str, Any]:
    """Returns non-sensitive lab identifiers for UI display."""
    return {
        "project_id": os.getenv("GCP_PROJECT_ID", "local-dev"),
        "region": os.getenv("GCP_REGION", "us-central1"),
        "spanner_instance_id": os.getenv(
            "SPANNER_INSTANCE_ID", "asla-spanner-instance"
        ),
        "spanner_database_id": os.getenv(
            "SPANNER_DATABASE_ID", "thelook-sec-db"
        ),
        "bigquery_dataset_id": os.getenv(
            "BIGQUERY_DATASET_ID", "asla_security_logs"
        ),
        "live_logs_dataset_id": os.getenv(
            "LIVE_LOGS_DATASET_ID", "asla_live_logs"
        ),
        "data_agent_id": os.getenv("DATA_AGENT_ID", "asla-soc-analyst"),
        "enable_iap": os.getenv("ENABLE_IAP", "false").lower() == "true",
    }


@app.get("/api/users")
def api_list_users() -> dict[str, Any]:
    """Lists demo storefront personas and customer records."""
    users = list_users()
    personas = [u for u in users if u["user_id"] in (1001, 2048, 3072)]
    return {"personas": personas, "total_users": len(users)}


@app.get("/api/users/{user_id}/orders")
def api_list_user_orders(
    request: Request,
    user_id: int = Path(..., ge=1, le=MAX_INT64),
    mode: str | None = Query(default=None),
) -> JSONResponse:
    """Returns order history; enforces ownership checks in safe mode."""
    resolved_mode = _resolve_mode(request, mode)
    trace_id = extract_trace_id(request.headers.get("X-Cloud-Trace-Context"))
    client_ip = _resolve_client_ip(request)
    geo = _resolve_geo_country(request)
    ua = request.headers.get("User-Agent", "")
    session_uid = _resolve_session_user_id(request)

    is_cross = session_uid is not None and session_uid != user_id
    if resolved_mode == "safe" and (session_uid is None or is_cross):
        err_msg = (
            "Blocked cross-account order list access (Hardened Mode)."
            if is_cross
            else "Blocked unauthenticated order list access (Hardened Mode)."
        )
        emit_security_event(
            event_type="ORDER_ACCESS",
            severity="WARNING",
            trace_id=trace_id,
            attack_category="BROKEN_ACCESS_CONTROL_IDOR",
            http_method="GET",
            request_path=f"/api/users/{user_id}/orders",
            http_status=403,
            client_ip=client_ip,
            geo_country=geo,
            user_agent=ua,
            session_user_id=session_uid,
            target_user_id=user_id,
            resource_owner_id=user_id,
            is_cross_account_access=is_cross,
            error_message=err_msg,
        )
        return JSONResponse(
            status_code=403,
            content={
                "error": "Forbidden: cannot list another customer's orders.",
                "user_id": user_id,
                "mode": resolved_mode,
                "trace_id": trace_id,
            },
        )

    orders = list_user_orders(user_id)
    if is_cross:
        emit_security_event(
            event_type="ORDER_ACCESS",
            severity="WARNING",
            trace_id=trace_id,
            attack_category="BROKEN_ACCESS_CONTROL_IDOR",
            http_method="GET",
            request_path=f"/api/users/{user_id}/orders",
            http_status=200,
            client_ip=client_ip,
            geo_country=geo,
            user_agent=ua,
            session_user_id=session_uid,
            target_user_id=user_id,
            resource_owner_id=user_id,
            is_cross_account_access=True,
            row_count_returned=len(orders),
        )
    return JSONResponse(
        status_code=200,
        content={
            "user_id": user_id,
            "orders": orders,
            "is_cross_account_access": is_cross,
            "mode": resolved_mode,
            "trace_id": trace_id,
        },
    )


@app.get("/api/products")
def api_list_products() -> dict[str, Any]:
    """Returns the full TheLook product catalog."""
    products = list_products()
    return {"products": products, "count": len(products)}


@app.get("/api/products/search")
def api_search_products(
    request: Request,
    q: str = Query(default="", max_length=500),
    mode: str | None = Query(default=None),
) -> JSONResponse:
    """Searches products in Cloud Spanner (vuln or safe mode)."""
    resolved_mode = _resolve_mode(request, mode)
    trace_id = extract_trace_id(request.headers.get("X-Cloud-Trace-Context"))
    client_ip = _resolve_client_ip(request)
    geo = _resolve_geo_country(request)
    ua = request.headers.get("User-Agent", "")
    session_uid = _resolve_session_user_id(request)

    try:
        rows, sql_text = search_products(q, mode=resolved_mode)
    except SpannerQueryError as exc:
        emit_security_event(
            event_type="SQL_EXECUTION_ERROR",
            severity="ERROR",
            trace_id=trace_id,
            attack_category="SQL_INJECTION",
            http_method="GET",
            request_path="/api/products/search",
            query_string=str(request.url.query),
            http_status=500,
            client_ip=client_ip,
            geo_country=geo,
            user_agent=ua,
            session_user_id=session_uid,
            sql_executed=exc.sql,
            row_count_returned=0,
            error_message=str(exc),
            extra={"spanner_status_code": exc.status_code},
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": "Database query failed.",
                "spanner_status_code": exc.status_code,
                "detail": str(exc),
                "mode": resolved_mode,
                "sql_executed": exc.sql,
                "trace_id": trace_id,
            },
        )

    is_suspicious = resolved_mode == "vuln" and (
        "'" in q or "UNION" in q.upper() or "--" in q
    )
    emit_security_event(
        event_type="PRODUCT_SEARCH",
        severity="WARNING" if is_suspicious else "INFO",
        trace_id=trace_id,
        attack_category="SQL_INJECTION" if is_suspicious else "BENIGN",
        http_method="GET",
        request_path="/api/products/search",
        query_string=str(request.url.query),
        http_status=200,
        client_ip=client_ip,
        geo_country=geo,
        user_agent=ua,
        session_user_id=session_uid,
        sql_executed=sql_text,
        row_count_returned=len(rows),
    )
    return JSONResponse(
        status_code=200,
        content={
            "query": q,
            "mode": resolved_mode,
            "count": len(rows),
            "products": rows,
            "sql_executed": sql_text,
            "trace_id": trace_id,
        },
    )


@app.post("/api/auth/login")
def api_login(request: Request, body: LoginRequest) -> JSONResponse:
    """Authenticates a user and detects credential stuffing bursts."""
    resolved_mode = _resolve_mode(request, body.mode)
    trace_id = extract_trace_id(request.headers.get("X-Cloud-Trace-Context"))
    client_ip = _resolve_client_ip(request)
    geo = _resolve_geo_country(request)
    ua = request.headers.get("User-Agent", "")

    if resolved_mode == "safe":
        with _AUTH_LOCK:
            recent = _AUTH_FAILURES.get(client_ip)
            now = time.monotonic()
            active_failures = (
                sum(1 for ts in recent if ts >= now - ATO_WINDOW_SECONDS)
                if recent
                else 0
            )
        if active_failures >= SAFE_LOGIN_RATE_LIMIT:
            emit_security_event(
                event_type="AUTH_RATE_LIMITED",
                severity="WARNING",
                trace_id=trace_id,
                attack_category="ATO_CREDENTIAL_STUFFING",
                http_method="POST",
                request_path="/api/auth/login",
                http_status=429,
                client_ip=client_ip,
                geo_country=geo,
                user_agent=ua,
                error_message="Login rate limit exceeded in Hardened Mode.",
            )
            return JSONResponse(
                status_code=429,
                content={
                    "authenticated": False,
                    "error": "Too many failed login attempts (Hardened Mode).",
                    "mode": resolved_mode,
                    "trace_id": trace_id,
                },
            )

    user, target, sql_text = authenticate_user(body.email, body.password)
    target_uid = target["user_id"] if target else None

    if user is None:
        fail_count, trigger_stuffing_alert = _record_auth_failure(client_ip)
        emit_security_event(
            event_type="AUTH_FAILURE",
            severity="WARNING",
            trace_id=trace_id,
            attack_category="ATO_CREDENTIAL_STUFFING",
            http_method="POST",
            request_path="/api/auth/login",
            http_status=401,
            client_ip=client_ip,
            geo_country=geo,
            user_agent=ua,
            target_user_id=target_uid,
            resource_owner_id=target_uid,
            sql_executed=sql_text,
            error_message="Invalid credentials",
            extra={
                "target_email": body.email,
                "failure_reason": "INVALID_PASSWORD",
                "rolling_failure_count": fail_count,
            },
        )
        if trigger_stuffing_alert:
            emit_security_event(
                event_type="CREDENTIAL_STUFFING_DETECTED",
                severity="ERROR",
                trace_id=trace_id,
                attack_category="ATO_CREDENTIAL_STUFFING",
                http_method="POST",
                request_path="/api/auth/login",
                http_status=401,
                client_ip=client_ip,
                geo_country=geo,
                user_agent=ua,
                target_user_id=target_uid,
                resource_owner_id=target_uid,
                sql_executed=sql_text,
                error_message=(
                    f"{fail_count} failed logins from {client_ip} within 120s."
                ),
                extra={
                    "target_email": body.email,
                    "rolling_failure_count": fail_count,
                },
            )
        return JSONResponse(
            status_code=401,
            content={
                "authenticated": False,
                "error": "Invalid email or password.",
                "rolling_failure_count": fail_count,
                "stuffing_alert_emitted": trigger_stuffing_alert,
                "mode": resolved_mode,
                "trace_id": trace_id,
            },
        )

    emit_security_event(
        event_type="AUTH_SUCCESS",
        severity="INFO",
        trace_id=trace_id,
        attack_category="BENIGN",
        http_method="POST",
        request_path="/api/auth/login",
        http_status=200,
        client_ip=client_ip,
        geo_country=geo,
        user_agent=ua,
        session_user_id=user["user_id"],
        target_user_id=user["user_id"],
        resource_owner_id=user["user_id"],
        sql_executed=sql_text,
        extra={"target_email": body.email},
    )
    return JSONResponse(
        status_code=200,
        content={
            "authenticated": True,
            "user": user,
            "mode": resolved_mode,
            "trace_id": trace_id,
        },
    )


@app.post("/api/account/profile")
def api_update_profile(
    request: Request, body: ProfileUpdateRequest
) -> JSONResponse:
    """Updates sensitive account profile attributes in Cloud Spanner."""
    resolved_mode = _resolve_mode(request, body.mode)
    trace_id = extract_trace_id(request.headers.get("X-Cloud-Trace-Context"))
    client_ip = _resolve_client_ip(request)
    geo = _resolve_geo_country(request)
    ua = request.headers.get("User-Agent", "")
    session_uid = _resolve_session_user_id(request)

    is_cross = session_uid is not None and session_uid != body.user_id
    if resolved_mode == "safe" and (session_uid is None or is_cross):
        emit_security_event(
            event_type="SENSITIVE_PROFILE_CHANGE_BLOCKED",
            severity="WARNING",
            trace_id=trace_id,
            attack_category="ATO_CREDENTIAL_STUFFING",
            http_method="POST",
            request_path="/api/account/profile",
            http_status=403,
            client_ip=client_ip,
            geo_country=geo,
            user_agent=ua,
            session_user_id=session_uid,
            target_user_id=body.user_id,
            resource_owner_id=body.user_id,
            is_cross_account_access=is_cross,
            error_message="Ownership check failed in Hardened Mode.",
        )
        return JSONResponse(
            status_code=403,
            content={
                "error": "Forbidden: session does not own this profile.",
                "mode": resolved_mode,
                "trace_id": trace_id,
            },
        )

    updated, sql_text = update_account_profile(
        body.user_id, body.email, body.street_address
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="User not found.")

    emit_security_event(
        event_type="SENSITIVE_PROFILE_CHANGE",
        severity="WARNING",
        trace_id=trace_id,
        attack_category="ATO_CREDENTIAL_STUFFING",
        http_method="POST",
        request_path="/api/account/profile",
        http_status=200,
        client_ip=client_ip,
        geo_country=geo,
        user_agent=ua,
        session_user_id=session_uid,
        target_user_id=body.user_id,
        resource_owner_id=body.user_id,
        is_cross_account_access=is_cross,
        sql_executed=sql_text,
        extra={
            "updated_email": updated["email"],
            "updated_street_address": updated["street_address"],
        },
    )
    return JSONResponse(
        status_code=200,
        content={
            "updated": True,
            "user": updated,
            "sql_executed": sql_text,
            "mode": resolved_mode,
            "trace_id": trace_id,
        },
    )


@app.get("/api/orders/{order_id}")
def api_get_order(
    request: Request,
    order_id: int = Path(..., ge=1, le=MAX_INT64),
    mode: str | None = Query(default=None),
) -> JSONResponse:
    """Fetches an order; logs cross-account IDOR or blocks in safe mode."""
    resolved_mode = _resolve_mode(request, mode)
    trace_id = extract_trace_id(request.headers.get("X-Cloud-Trace-Context"))
    client_ip = _resolve_client_ip(request)
    geo = _resolve_geo_country(request)
    ua = request.headers.get("User-Agent", "")
    session_uid = _resolve_session_user_id(request)

    if resolved_mode == "safe" and session_uid is None:
        emit_security_event(
            event_type="ORDER_ACCESS",
            severity="WARNING",
            trace_id=trace_id,
            attack_category="BROKEN_ACCESS_CONTROL_IDOR",
            http_method="GET",
            request_path=f"/api/orders/{order_id}",
            http_status=403,
            client_ip=client_ip,
            geo_country=geo,
            user_agent=ua,
            session_user_id=None,
            is_cross_account_access=False,
            target_order_id=order_id,
            error_message=(
                "Blocked unauthenticated order access (Hardened Mode)."
            ),
        )
        return JSONResponse(
            status_code=403,
            content={
                "error": "Forbidden: authentication required to view orders.",
                "order_id": order_id,
                "mode": resolved_mode,
                "trace_id": trace_id,
            },
        )

    order, sql_text = get_order(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")

    owner_id = order["user_id"]
    is_cross = session_uid is not None and session_uid != owner_id

    if resolved_mode == "safe" and is_cross:
        emit_security_event(
            event_type="ORDER_ACCESS",
            severity="WARNING",
            trace_id=trace_id,
            attack_category="BROKEN_ACCESS_CONTROL_IDOR",
            http_method="GET",
            request_path=f"/api/orders/{order_id}",
            http_status=403,
            client_ip=client_ip,
            geo_country=geo,
            user_agent=ua,
            session_user_id=session_uid,
            target_user_id=owner_id,
            resource_owner_id=owner_id,
            is_cross_account_access=is_cross,
            target_order_id=order_id,
            sql_executed=sql_text,
            error_message="Blocked cross-account order access (Hardened Mode).",
        )
        return JSONResponse(
            status_code=403,
            content={
                "error": "Forbidden: order belongs to another customer.",
                "order_id": order_id,
                "mode": resolved_mode,
                "trace_id": trace_id,
            },
        )

    emit_security_event(
        event_type="ORDER_ACCESS",
        severity="WARNING" if is_cross else "INFO",
        trace_id=trace_id,
        attack_category="BROKEN_ACCESS_CONTROL_IDOR" if is_cross else "BENIGN",
        http_method="GET",
        request_path=f"/api/orders/{order_id}",
        http_status=200,
        client_ip=client_ip,
        geo_country=geo,
        user_agent=ua,
        session_user_id=session_uid,
        target_user_id=owner_id,
        resource_owner_id=owner_id,
        is_cross_account_access=is_cross,
        target_order_id=order_id,
        sql_executed=sql_text,
        row_count_returned=1,
    )
    return JSONResponse(
        status_code=200,
        content={
            "order": order,
            "is_cross_account_access": is_cross,
            "sql_executed": sql_text,
            "mode": resolved_mode,
            "trace_id": trace_id,
        },
    )


@app.get("/api/users/{user_id}/pii")
def api_get_user_pii(
    request: Request,
    user_id: int = Path(..., ge=1, le=MAX_INT64),
    mode: str | None = Query(default=None),
) -> JSONResponse:
    """Fetches customer PII; logs cross-account IDOR or blocks in safe mode."""
    resolved_mode = _resolve_mode(request, mode)
    trace_id = extract_trace_id(request.headers.get("X-Cloud-Trace-Context"))
    client_ip = _resolve_client_ip(request)
    geo = _resolve_geo_country(request)
    ua = request.headers.get("User-Agent", "")
    session_uid = _resolve_session_user_id(request)

    is_cross = session_uid is not None and session_uid != user_id
    if resolved_mode == "safe" and (session_uid is None or is_cross):
        emit_security_event(
            event_type="PII_RECORD_ACCESS",
            severity="WARNING",
            trace_id=trace_id,
            attack_category="BROKEN_ACCESS_CONTROL_IDOR",
            http_method="GET",
            request_path=f"/api/users/{user_id}/pii",
            http_status=403,
            client_ip=client_ip,
            geo_country=geo,
            user_agent=ua,
            session_user_id=session_uid,
            target_user_id=user_id,
            resource_owner_id=user_id,
            is_cross_account_access=is_cross,
            error_message="Blocked cross-account PII access (Hardened Mode).",
        )
        return JSONResponse(
            status_code=403,
            content={
                "error": "Forbidden: cannot read another customer's PII.",
                "user_id": user_id,
                "mode": resolved_mode,
                "trace_id": trace_id,
            },
        )

    user, sql_text = get_user_pii(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found.")

    emit_security_event(
        event_type="PII_RECORD_ACCESS",
        severity="ERROR" if is_cross else "INFO",
        trace_id=trace_id,
        attack_category="BROKEN_ACCESS_CONTROL_IDOR" if is_cross else "BENIGN",
        http_method="GET",
        request_path=f"/api/users/{user_id}/pii",
        http_status=200,
        client_ip=client_ip,
        geo_country=geo,
        user_agent=ua,
        session_user_id=session_uid,
        target_user_id=user_id,
        resource_owner_id=user_id,
        is_cross_account_access=is_cross,
        sql_executed=sql_text,
        row_count_returned=1,
    )
    return JSONResponse(
        status_code=200,
        content={
            "pii": user,
            "is_cross_account_access": is_cross,
            "sql_executed": sql_text,
            "mode": resolved_mode,
            "trace_id": trace_id,
        },
    )


@app.post("/api/simulate/{scenario}")
async def api_simulate(
    scenario: str,
    request: Request,
    body: SimulateRequest | None = None,
) -> JSONResponse:
    """Dispatches a live SQLi, ATO, IDOR, or full attack chain burst."""
    mode = _resolve_mode(request, body.mode if body else None)
    try:
        base_url, dispatch_mode = resolve_target_base_url(
            host_header=request.headers.get("Host") or request.url.netloc,
            forwarded_proto=request.headers.get("X-Forwarded-Proto")
            or request.url.scheme,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        report = await run_simulation(scenario, base_url=base_url, mode=mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    report["dispatch_mode"] = dispatch_mode
    return JSONResponse(status_code=200, content=report)


@app.get("/api/alerts/feed")
def api_alerts_feed(limit: int = Query(default=50, ge=1, le=100)) -> dict:
    """Pulls Cloud Monitoring Pub/Sub alerts and returns Spanner history."""
    return pull_and_sync_alerts(limit=limit)


@app.get("/api/telemetry/recent")
def api_recent_telemetry(
    limit: int = Query(default=60, ge=1, le=250),
) -> dict[str, Any]:
    """Returns recent structured security logs emitted by this instance."""
    logs = get_recent_logs(limit=limit)
    return {"logs": logs, "count": len(logs)}


@app.post("/api/demo/reset")
def api_demo_reset(request: Request) -> dict[str, Any]:
    """Restores Spanner demo rows, clears alerts, ATO windows, and log ring."""
    counts = reset_operational_store()
    clear_auth_tracking()
    clear_recent_logs()
    trace_id = extract_trace_id(request.headers.get("X-Cloud-Trace-Context"))
    emit_security_event(
        event_type="DEMO_RESET_COMPLETED",
        severity="INFO",
        trace_id=trace_id,
        http_method="POST",
        request_path="/api/demo/reset",
        http_status=200,
        client_ip=_resolve_client_ip(request),
    )
    return {"reset": True, "counts": counts, "trace_id": trace_id}
