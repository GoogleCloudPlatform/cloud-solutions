# Data Schemas and Deterministic Seeders

This directory defines the Cloud Spanner operational schema, the BigQuery
30-day historical security telemetry schema, and the deploy-time Cloud Run Job
seeders (`asla-seed-job`) that populate both engines before students start
Scenario 1.

## Files in this directory

| File | Purpose |
| :--- | :--- |
| `spanner_schema.sql` | Cloud Spanner GoogleSQL DDL (`users`, `products`, `orders`, `order_items`, `alert_incidents`). |
| `bigquery_schema.sql` | Reference BigQuery DDL for the 3 historical log tables and the `unified_security_telemetry` view. |
| `spanner_seed.py` | Idempotent seeder and reset helper for 52 customers, 16 products, 61 orders, and 61 order items. |
| `bq_log_seed.py` | Deterministic 30-day NDJSON generator and batch `WRITE_TRUNCATE` loader (~50,000 rows). |
| `seed_entrypoint.py` | Container entrypoint (`python3 -m data.seed_entrypoint`) invoked by `google_cloud_run_v2_job.asla_seed_job`. |

## Cloud Spanner operational schema (`thelook-sec-db`)

1.  **`users`**: Stores 52 customer profiles (`1001` Standard shopper, `2048`
    Standard shopper, `3072` VIP account targeted in ATO, and baseline accounts
    `1002..1050`) with synthetic `demo_sha256_placeholder_*` password hashes.
1.  **`products`**: Stores 16 `TheLook` catalog items mapped to 8 locally
    hosted studio thumbnails (`jacket`, `pullover`, `shoes`, `jeans`,
    `sunglasses`, `shirt`, `blazer`, `beanie`).
1.  **`orders` and `order_items`**: Stores orders `90100..90160`. Orders
    `90100..90104` belong to `user_id = 1001`, while orders `90107..90160`
    (54 orders) span 42 distinct non-`1001` victims for deterministic IDOR
    testing.
1.  **`alert_incidents`**: Stores Cloud Monitoring incidents pulled from
    Pub/Sub keyed by `PRIMARY KEY (incident_id)` so UI 2 (`/simulator`) renders
    idempotent alert state across container restarts.

## BigQuery historical dataset (`asla_security_logs`)

The seeder writes 16,657 correlated traces across three tables (49,971 total
rows) spanning `CURRENT_TIMESTAMP() - INTERVAL 30 DAY` to `CURRENT_TIMESTAMP()`
using a strict **1:1:1 `trace_id` cardinality invariant** so joining on
`trace_id` in `unified_security_telemetry` never multiplies rows or skews
`COUNT(*)` / `COUNTIF(...)` aggregates.

| Table or view | Role |
| :--- | :--- |
| `asla_security_logs.app_security_events` | Structured Cloud Run application security events (`run.googleapis.com/stdout`). |
| `asla_security_logs.http_request_logs` | HTTP request telemetry (`run.googleapis.com/requests`). |
| `asla_security_logs.spanner_data_access_logs` | Simulated Cloud Spanner Data Access Audit Logs (`cloudaudit.googleapis.com/data_access`). |
| `asla_security_logs.unified_security_telemetry` | Denormalized SQL view joining all three tables on `trace_id` and exposing `target_user_id` and `target_order_id`. |

## Embedded forensic ground truth (Scenario 1)

| Scenario | Attacker indicators | Seeded ground truth |
| :--- | :--- | :--- |
| **1.1 SQL Injection** | IP `45.155.205.109`, `User-Agent: sqlmap/1.8#stable` | 5 `INVALID_ARGUMENT` (`status_code = 3`) fuzzing probes, 3 tautologies, 2 `INFORMATION_SCHEMA` probes, and 2 seven-column `UNION ALL SELECT` queries (`250` rows returned on the main `users` dump). |
| **1.2 Auth Failures and ATO** | IP `185.220.101.42`, `geo_country = NL` | 38 `AUTH_FAILURE` events targeting VIP `target_user_id = 3072`, 1 `CREDENTIAL_STUFFING_DETECTED`, 1 `AUTH_SUCCESS`, and 1 `SENSITIVE_PROFILE_CHANGE` executing DML `UPDATE users ... WHERE user_id = 3072`. |
| **1.3 Broken Access Control and IDOR** | `session_user_id = 1001`, IP `198.51.100.77`, `python-requests/2.32.0` | 94 cross-account requests (`is_cross_account_access = TRUE`): 54 `ORDER_ACCESS` and 40 `PII_RECORD_ACCESS` events spanning 42 distinct victims. |

## Live telemetry dataset (`asla_live_logs`)

During Scenarios 2 and 3, Terraform routes live Cloud Run (`asla-web-app`) logs
and real Cloud Spanner Data Access Audit Logs into the regional Log Analytics
bucket `asla-security-bucket`, exposed in BigQuery as the linked dataset
`asla_live_logs`.
