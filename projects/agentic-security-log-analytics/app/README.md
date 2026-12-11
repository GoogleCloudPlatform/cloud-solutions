# Cloud Run Application (`asla-web-app`)

This directory contains the single-container FastAPI service that hosts both
**UI 1 (`/shop`)** and **UI 2 (`/simulator`)**, communicates with Cloud Spanner
(`thelook-sec-db`), pulls Cloud Monitoring incidents from Pub/Sub, and emits
structured JSON security telemetry to `stdout`.

## Concurrency and dual-mode design

1.  **Threadpool-offloaded handlers:** Every route that calls synchronous
    Cloud Spanner or Pub/Sub clients uses a synchronous `def` handler so
    FastAPI executes it on the worker threadpool rather than blocking the
    asyncio loop while `async def /api/simulate/{scenario}` dispatches HTTP
    self-requests.
1.  **Dual-mode simulator dispatch (`ENABLE_IAP`):** When `ENABLE_IAP=true`
    (Argolis), `POST /api/simulate/{scenario}` dispatches against local
    container loopback (`http://127.0.0.1:$PORT`) so Cloud Run built-in IAP
    does not reject simulated attack bursts. When `ENABLE_IAP=false`
    (Qwiklabs), it derives the external URL from the incoming `Host` header
    validated against an explicit allowlist (`*.run.app`, `localhost`,
    `127.0.0.1`) to prevent SSRF.
1.  **Read-only SQLi blast-radius containment:** `/api/products/search` always
    runs inside a read-only `database.snapshot()` with a 5-second timeout and
    a Python-side 250-row iteration cap (never a trailing SQL `LIMIT` clause),
    so `mode=vuln` demonstrates real Spanner SQLi audit logs without allowing
    DML or DDL execution.

## REST API contract

| Method and path | Purpose | Vulnerable (`vuln`) vs Hardened (`safe`) |
| :--- | :--- | :--- |
| `GET /shop`, `GET /simulator` | Serves UI 1 and UI 2 with English/Korean toggle (`localStorage`). | Mode toggle passed via `?mode=` and `X-Security-Mode`. |
| `GET /api/health`, `GET /api/config` | Liveness probe and non-sensitive lab resource identifiers. | Identical in both modes. |
| `GET /api/users`, `GET /api/users/{user_id}/orders`, `GET /api/products` | Storefront catalog, personas (`1001`, `2048`, `3072`), and order history. | Identical in both modes. |
| `GET /api/products/search?q=<q>&mode=<vuln\|safe>` | Searches `products` in a read-only Spanner snapshot. | `vuln` concatenates `q` into a 7-column query; `safe` uses parameterized `@q`. |
| `POST /api/auth/login` | Authenticates customer credentials; tracks 120s per-IP failures. | Emits `CREDENTIAL_STUFFING_DETECTED` at `>= 20` failures; `safe` returns HTTP `429` at `>= 5` failures. |
| `POST /api/account/profile` | Updates customer email and street address via Spanner DML `UPDATE`. | Emits `SENSITIVE_PROFILE_CHANGE`; `safe` returns HTTP `403` unless `X-Session-User-Id == user_id`. |
| `GET /api/orders/{order_id}` | Reads order details and line items from Spanner. | Always emits `ORDER_ACCESS` with `is_cross_account_access`; `safe` returns HTTP `403` on mismatch. |
| `GET /api/users/{user_id}/pii` | Reads customer PII (`email`, `street_address`, `ssn_last4`). | Always emits `PII_RECORD_ACCESS` with `is_cross_account_access`; `safe` returns HTTP `403` on mismatch. |
| `POST /api/simulate/{scenario}` | Dispatches `sqli`, `ato`, `idor`, or `all` bursts asynchronously. | Passes active `mode` to all target `/api/*` calls. |
| `GET /api/alerts/feed` | Pulls bounded Pub/Sub alerts, upserts into Spanner `alert_incidents`. | Handles empty queue `DeadlineExceeded` and drops malformed poison pills safely. |
| `GET /api/telemetry/recent` | Returns up to 250 recent structured JSON logs from memory ring buffer. | Identical in both modes. |
| `POST /api/demo/reset` | Restores Spanner seed tables, clears `alert_incidents`, ATO windows, and log ring. | Emits `DEMO_RESET_COMPLETED`. |

## Structured JSON logging contract

`app/services/log_emitter.py` writes single-line JSON entries to `stdout` so
Cloud Logging indexes fields under `jsonPayload.*` with trace correlation via
`logging.googleapis.com/trace`. Key fields include `event_type`, `severity`,
`attack_category`, `client_ip`, `geo_country`, `user_agent`, `session_user_id`,
`target_user_id`, `resource_owner_id`, `is_cross_account_access`,
`target_order_id`, and `sql_executed`.

## Local development

Install hash-locked Python dependencies and start the server in offline mock
mode:

```bash
pip install --require-hashes -r app/requirements.txt
DISABLE_GCP_CLIENTS=true uvicorn app.main:app --host 0.0.0.0 --port 8088 --reload
```
