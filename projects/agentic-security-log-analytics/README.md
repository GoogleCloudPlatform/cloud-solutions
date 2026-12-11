# Agentic Security Log Analytics Lab (`agentic-security-log-analytics`)

This repository contains the reference architecture, Terraform infrastructure
configuration, Cloud Run web application, deploy-time Cloud Run seeding job,
pre-generated security log dataset, and student walkthrough for the
**Agentic Security Log Analytics** Qwiklabs hands-on lab.

## Overview

### Plain-English objective

This project deploys an e-commerce web application, a built-in cyber attack
simulator, a governed **BigQuery Conversational Analytics Data Agent**, and a
unified security telemetry pipeline on Google Cloud. Security analysts
investigate 30 days of historical attack logs using natural language in
**BigQuery Conversational Analytics** and detect live attacks in real time
using **Cloud Logging Log-based Alerts**.

### Limits of current practice

Security Operations Center (SOC) teams collect high-volume telemetry across
application logs, HTTP access logs, and database audit logs. When investigating
multi-stage attacks across these data sources, analysts face three bottlenecks:

1.  **Siloed telemetry schemas:** Web application authentication events, HTTP
    request headers, and database query audit logs live in separate storage
    tiers with incompatible schemas, preventing cross-layer correlation during
    an incident.
1.  **High SQL barrier for threat hunting:** Investigating 30-day historical
    log windows across nested JSON payloads (`protoPayload` and `jsonPayload`)
    requires complex regular expressions and manual SQL joins, slowing down
    root-cause triage.
1.  **Blind spots at the database tier:** Perimeter Web Application Firewalls
    (WAFs) inspect incoming HTTP traffic, but teams rarely correlate
    application-layer requests with database-layer **Cloud Spanner Data Access
    Audit Logs** (`cloudaudit.googleapis.com/data_access`) to verify whether an
    injection payload executed against the backend database or failed with
    parser errors.

### Architectural approach

This lab implements a dual-stream **Security Log Analytics** architecture over
a live `thelook` e-commerce application running on **Cloud Run** and backed by
**Cloud Spanner**:

- **Single Cloud Run application with bilingual dual web interfaces:** Hosts
  **UI 1 (`/shop`)**, the customer-facing `TheLook` E-Commerce Storefront, and
  **UI 2 (`/simulator`)**, the Red Team Attack Simulator and Telemetry Console,
  with an English/Korean language toggle and a Vulnerable (`vuln`) vs Hardened
  (`safe`) posture switch. Under Qwiklabs (`ENABLE_IAP=false`), `/simulator`
  dispatches bursts against the service's allowlisted external URL; under
  Argolis (`ENABLE_IAP=true`), it dispatches over local loopback
  (`http://127.0.0.1:$PORT`) so Identity-Aware Proxy (IAP) does not block
  simulated requests.
- **Deploy-time Cloud Run Job seeding (`asla-seed-job`):** Executes during
  `terraform apply` (`gcloud run jobs execute --wait`) to idempotently populate
  Cloud Spanner (`thelook-sec-db`) and batch-load 30 days (~50,000 rows) of
  correlated security logs into BigQuery (`asla_security_logs`) via
  `WRITE_TRUNCATE` (zero streaming buffer). Both Qwiklabs and Argolis students
  can start Scenario 1 in BigQuery immediately without opening the web app
  first.
- **Governed BigQuery Conversational Analytics Data Agent:** Terraform
  provisions a published Data Agent (`asla-soc-analyst-<hex>`) grounded on
  `asla_security_logs.unified_security_telemetry` with SOC system instructions,
  security glossary terms, and verified SQLi/ATO/IDOR queries, alongside direct
  stateless view chat as a fallback.
- **Full-stack Cloud Spanner audit logging and Log Analytics sink:** Terraform
  enables `ADMIN_READ`, `DATA_READ`, and `DATA_WRITE` Data Access Audit Logs on
  `spanner.googleapis.com`, routes live Cloud Run and Spanner audit logs via a
  Cloud Logging sink (`asla-security-logs-sink`) into a regional Log Analytics
  bucket (`asla-security-bucket`), and exposes them in BigQuery as
  `asla_live_logs`.
- **Pub/Sub alert feed for Qwiklabs and Argolis parity:** Real-time **Logging
  Query Language (LQL)** Log-based Alerts publish incidents to a Cloud
  Monitoring **Pub/Sub** notification channel (`asla-simulator-alerts-pubsub`).
  Cloud Run pulls alerts on `GET /api/alerts/feed` and persists them in Cloud
  Spanner (`alert_incidents`), working identically behind Argolis IAP and
  across container restarts.

### Scope and non-scope

The following table defines the scope and non-scope of this project:

| Boundary | Included in scope | Excluded from scope (non-scope) |
| :--- | :--- | :--- |
| **Telemetry sources** | Cloud Run HTTP request logs (`run.googleapis.com/requests`), structured JSON application logs (`run.googleapis.com/stdout`), and Cloud Spanner Data Access Audit Logs (`cloudaudit.googleapis.com/data_access`). | VPC Flow Logs, Cloud DNS logs, and external third-party firewall appliances. |
| **Attack scenarios** | SQL Injection (SQLi) against Cloud Spanner, Authentication Failures and Account Takeover (ATO), and Broken Access Control / Insecure Direct Object Reference (IDOR). | Distributed Denial of Service (DDoS) volumetric testing, container escape exploits, and malware binary analysis. |
| **Compute footprint** | Serverless single-container **Cloud Run** service (`asla-web-app`) and deploy-time seeding job (`asla-seed-job`). | Separate external Compute Engine VMs or unmanaged Kubernetes clusters. |
| **Analysis and alerting tools** | **BigQuery Conversational Analytics** (Data Agent and BigQuery Studio), **Cloud Logging Logs Explorer (LQL)**, and **Cloud Monitoring Alerting Incidents** (Pub/Sub notification channel). | External third-party SIEM platforms and direct unauthenticated Cloud Monitoring webhooks. |

## System architecture

The diagram below illustrates the data flow across the Cloud Run service,
deploy-time seeding job, Cloud Spanner, Cloud Logging, Cloud Monitoring,
Pub/Sub, and BigQuery Conversational Analytics:

<!-- markdownlint-disable MD013 -->
<!-- MERMAID-DIAGRAM-START
%%{init: {"flowchart": {"nodeSpacing": 42, "rankSpacing": 52}}}%%
flowchart TD
    User["<div style='display:flex;align-items:center;gap:12px;text-align:left;padding:6px 14px 6px 8px;'><div style='width:40px;max-width:40px;flex-shrink:0;'><img src='{{mdi:person:#4285F4}}' width='40' height='40' style='max-width:40px!important;height:40px;display:block;'/></div><div style='line-height:1.35;white-space:nowrap;'><b style='font-size:14px;color:#202124;'>User (Security Analyst)</b><br/><span style='font-size:11px;color:#5F6368;'>Hunts Threats, Builds Alerts &amp; Runs Simulations</span></div></div>"]

    subgraph CloudRun ["Cloud Run Service (asla-web-app) &amp; Seed Job"]
        SimUI["<div style='display:flex;align-items:center;gap:12px;text-align:left;padding:6px 14px 6px 8px;'><div style='width:40px;max-width:40px;flex-shrink:0;'><img src='{{gcp:CloudRun}}' width='40' height='40' style='max-width:40px!important;height:40px;display:block;'/></div><div style='line-height:1.35;white-space:nowrap;'><b style='font-size:14px;color:#202124;'>UI 2: Attack Simulator (/simulator)</b><br/><span style='font-size:11px;color:#5F6368;'>Dual-Mode SQLi, ATO &amp; IDOR Bursts + Alert Feed</span></div></div>"]
        ShopUI["<div style='display:flex;align-items:center;gap:12px;text-align:left;padding:6px 14px 6px 8px;'><div style='width:40px;max-width:40px;flex-shrink:0;'><img src='{{gcp:CloudRun}}' width='40' height='40' style='max-width:40px!important;height:40px;display:block;'/></div><div style='line-height:1.35;white-space:nowrap;'><b style='font-size:14px;color:#202124;'>UI 1: TheLook Storefront (/shop &amp; /api/*)</b><br/><span style='font-size:11px;color:#5F6368;'>Search, Login, Orders &amp; Structured Security Logs</span></div></div>"]
        SeedJob["<div style='display:flex;align-items:center;gap:12px;text-align:left;padding:6px 14px 6px 8px;'><div style='width:40px;max-width:40px;flex-shrink:0;'><img src='{{gcp:CloudRun}}' width='40' height='40' style='max-width:40px!important;height:40px;display:block;'/></div><div style='line-height:1.35;white-space:nowrap;'><b style='font-size:14px;color:#202124;'>Cloud Run Job (asla-seed-job)</b><br/><span style='font-size:11px;color:#5F6368;'>Deploy-Time Spanner &amp; 30-Day BigQuery Batch Seed</span></div></div>"]
    end

    SpannerDB["<div style='display:flex;align-items:center;gap:12px;text-align:left;padding:6px 14px 6px 8px;'><div style='width:40px;max-width:40px;flex-shrink:0;'><img src='{{gcp:CloudSpanner}}' width='40' height='40' style='max-width:40px!important;height:40px;display:block;'/></div><div style='line-height:1.35;white-space:nowrap;'><b style='font-size:14px;color:#202124;'>Cloud Spanner (thelook-sec-db)</b><br/><span style='font-size:11px;color:#5F6368;'>Operational DB + Data Access Audit Logs + Incidents</span></div></div>"]

    CloudLogging["<div style='display:flex;align-items:center;gap:12px;text-align:left;padding:6px 14px 6px 8px;'><div style='width:40px;max-width:40px;flex-shrink:0;'><img src='{{gcp:Observability}}' width='40' height='40' style='max-width:40px!important;height:40px;display:block;'/></div><div style='line-height:1.35;white-space:nowrap;'><b style='font-size:14px;color:#202124;'>Cloud Logging (Sink &amp; Log Analytics Bucket)</b><br/><span style='font-size:11px;color:#5F6368;'>Routes App, HTTP &amp; Spanner Data Access Audit Logs</span></div></div>"]

    CloudMonitoring["<div style='display:flex;align-items:center;gap:12px;text-align:left;padding:6px 14px 6px 8px;'><div style='width:40px;max-width:40px;flex-shrink:0;'><img src='{{gcp:Observability}}' width='40' height='40' style='max-width:40px!important;height:40px;display:block;'/></div><div style='line-height:1.35;white-space:nowrap;'><b style='font-size:14px;color:#202124;'>Cloud Monitoring (Log-Based Alerts)</b><br/><span style='font-size:11px;color:#5F6368;'>Real-Time LQL Detection Rules &amp; Incidents</span></div></div>"]

    PubSubAlerts["<div style='display:flex;align-items:center;gap:12px;text-align:left;padding:6px 14px 6px 8px;'><div style='width:40px;max-width:40px;flex-shrink:0;'><img src='{{gcp:DataAnalytics}}' width='40' height='40' style='max-width:40px!important;height:40px;display:block;'/></div><div style='line-height:1.35;white-space:nowrap;'><b style='font-size:14px;color:#202124;'>Pub/Sub (asla-monitoring-alerts)</b><br/><span style='font-size:11px;color:#5F6368;'>IAP-Safe Alert Channel (Pulled via /api/alerts/feed)</span></div></div>"]

    BigQueryCA["<div style='display:flex;align-items:center;gap:12px;text-align:left;padding:6px 14px 6px 8px;'><div style='width:40px;max-width:40px;flex-shrink:0;'><img src='{{gcp:BigQuery}}' width='40' height='40' style='max-width:40px!important;height:40px;display:block;'/></div><div style='line-height:1.35;white-space:nowrap;'><b style='font-size:14px;color:#202124;'>BigQuery Conversational Analytics</b><br/><span style='font-size:11px;color:#5F6368;'>SOC Data Agent + 30-Day Logs + Linked Live Dataset</span></div></div>"]

    User --&gt;|"1. Hunt 30-Day Threats via SOC Data Agent"| BigQueryCA
    User --&gt;|"2. Configure LQL Log-Based Alerts"| CloudMonitoring
    User --&gt;|"3. Trigger Simulated Attacks"| SimUI
    SeedJob --&gt;|"0a. Seed Operational Tables"| SpannerDB
    SeedJob --&gt;|"0b. Batch Load 30-Day Telemetry"| BigQueryCA
    SimUI --&gt;|"4. HTTP Attack Bursts (SQLi, ATO, IDOR)"| ShopUI
    ShopUI <--&gt;|"5. ExecuteStreamingSql &amp; DML"| SpannerDB
    ShopUI --&gt;|"6a. App &amp; HTTP Request Logs"| CloudLogging
    SpannerDB --&gt;|"6b. Data Access Audit Logs (request.sql)"| CloudLogging
    CloudLogging --&gt;|"7a. Evaluate Real-Time LQL Rules"| CloudMonitoring
    CloudLogging --&gt;|"7b. Linked Log Analytics Dataset"| BigQueryCA
    CloudMonitoring --&gt;|"8a. Publish Alert Incident"| PubSubAlerts
    PubSubAlerts -.-&gt;|"8b. Pull &amp; Persist in Spanner"| SimUI

    style CloudRun fill:#F8F9FA,stroke:#dadce0,color:#202124,stroke-width:1.5px,rx:10px,ry:10px

    style User fill:#FFFFFF,stroke:#4285F4,color:#202124,stroke-width:2px,rx:8px,ry:8px
    style SimUI fill:#FFFFFF,stroke:#EA4335,color:#202124,stroke-width:2px,rx:8px,ry:8px
    style ShopUI fill:#FFFFFF,stroke:#4285F4,color:#202124,stroke-width:2px,rx:8px,ry:8px
    style SeedJob fill:#FFFFFF,stroke:#FBBC04,color:#202124,stroke-width:2px,rx:8px,ry:8px
    style SpannerDB fill:#FFFFFF,stroke:#34A853,color:#202124,stroke-width:2px,rx:8px,ry:8px
    style CloudLogging fill:#FFFFFF,stroke:#FBBC04,color:#202124,stroke-width:2px,rx:8px,ry:8px
    style CloudMonitoring fill:#FFFFFF,stroke:#EA4335,color:#202124,stroke-width:2px,rx:8px,ry:8px
    style PubSubAlerts fill:#FFFFFF,stroke:#4285F4,color:#202124,stroke-width:2px,rx:8px,ry:8px
    style BigQueryCA fill:#FFFFFF,stroke:#34A853,color:#202124,stroke-width:2px,rx:8px,ry:8px
MERMAID-DIAGRAM-SOURCE -->
![Mermaid Architecture Diagram](./README.svg)

<!-- MERMAID-DIAGRAM-END -->
<!-- markdownlint-enable MD013 -->

### Why a hybrid log architecture is required

Google Cloud Logging enforces two platform constraints that affect training
labs:

1.  **Audit log immutability:** Cloud Logging rejects `entries.write` API calls
    that attempt to write synthetic entries under reserved
    `cloudaudit.googleapis.com/*` log names.
1.  **Timestamp lookback limits:** Cloud Logging drops or delays indexing for
    log entries backdated across a 30-day window during rapid lab startup.

To deliver both a 30-day historical dataset and authentic real-time logs, this
project uses a two-part storage model:

- **Historical telemetry dataset (`asla_security_logs` in BigQuery):** The
  deploy-time Cloud Run Job (`asla-seed-job`) batch-loads 30 days of realistic
  e-commerce baseline traffic mixed with multi-stage SQLi, ATO, and IDOR attack
  campaigns into BigQuery tables (`app_security_events`, `http_request_logs`,
  `spanner_data_access_logs`, and the unified analytical view
  `unified_security_telemetry`) with a strict 1:1 `trace_id` cardinality
  invariant. Students query these tables immediately using the pre-provisioned
  **BigQuery Conversational Analytics Data Agent** during Scenario 1.
- **Live telemetry stream (`asla-security-bucket` -> `asla_live_logs`):**
  Terraform enables `ADMIN_READ`, `DATA_READ`, and `DATA_WRITE` audit logs on
  `spanner.googleapis.com`, routes Cloud Run (`asla-web-app`) logs and Cloud
  Spanner Data Access Audit Logs through `asla-security-logs-sink` (same-project
  log bucket sinks require no `writer_identity` IAM binding) into a regional Log
  Analytics bucket linked to BigQuery (`asla_live_logs`), while leaving
  `_Default` intact so Cloud Monitoring Log-based Alerts evaluate live traffic
  cleanly.

> [!NOTE]
>
> Under Argolis (`ENABLE_IAP=true`), `/simulator` dispatches sub-requests over
> local container loopback (`http://127.0.0.1:$PORT`) to avoid IAP redirects.
> Loopback calls still generate genuine `run.googleapis.com/stdout` security
> logs and genuine Cloud Spanner `cloudaudit.googleapis.com/data_access` audit
> logs (satisfying both LQL alert policies), whereas individual simulated
> sub-requests bypass Google Front End and do not emit separate
> `run.googleapis.com/requests` entries.

## User interfaces, endpoints, and attack scenarios

### Web interfaces

The Cloud Run service (`asla-web-app`) provides two Light-theme browser views
connected by a shared top navigation bar with an English/Korean language toggle
and a `Reset Demo Data` confirmation modal:

| Interface | Route | Core capabilities |
| :--- | :--- | :--- |
| **UI 1: `TheLook` E-Commerce Storefront** | `/shop` (`shopping_mall_url`) | Displays the 16-item catalog with local studio thumbnails, search bar with live SQL preview, customer persona switcher (`1001`, `2048`, `3072`), login form, order history and direct Order IDOR probe, and account profile editor backed by Cloud Spanner (`thelook-sec-db`). Toggles between **Vulnerable Mode (`vuln`)** and **Hardened Mode (`safe`)**. |
| **UI 2: Red Team Attack Simulator and Telemetry Console** | `/simulator` (`attack_simulator_url`) | Provides 1-click simulation cards for **Scenario 1 (SQLi)**, **Scenario 2 (ATO)**, **Scenario 3 (IDOR)**, and **Run Full Attack Chain**, plus a live outbound HTTP/SQL inspector, structured `stdout` telemetry viewer, copy-ready LQL alert cards, and a **Live Cloud Monitoring Alert Feed** powered by Pub/Sub and Cloud Spanner. |

### REST API endpoints

The FastAPI backend exposes the following endpoints using threadpool-offloaded
synchronous handlers for Cloud Spanner and Pub/Sub calls:

| Method and path | Purpose | Emitted telemetry |
| :--- | :--- | :--- |
| `GET /api/users`, `GET /api/users/{user_id}/orders`, `GET /api/products` | Serves storefront personas (`1001`, `2048`, `3072`), order history, and product catalog. | Standard Cloud Spanner read audit logs. |
| `GET /api/products/search?q=<query>&mode=<vuln\|safe>` | Searches `products` inside a read-only Spanner snapshot (5s timeout, Python 250-row cap). In `vuln` mode, concatenates `q` into a 7-column query; in `safe` mode, uses `@q`. | Emits `PRODUCT_SEARCH` or `SQL_EXECUTION_ERROR` on `stdout` plus Spanner `ExecuteStreamingSql` Data Access audit log (`protoPayload.request.sql`). |
| `POST /api/auth/login` | Validates credentials against `users` and tracks 120s per-IP failure counts. Enforces HTTP `429` rate limit in `safe` mode. | Emits `AUTH_SUCCESS` or `AUTH_FAILURE`, plus `CREDENTIAL_STUFFING_DETECTED` once per-IP failures reach `>= 20` within 120 seconds. |
| `POST /api/account/profile` | Updates `email` and `street_address` via Spanner DML `UPDATE`. Enforces HTTP `403` ownership check in `safe` mode. | Emits `SENSITIVE_PROFILE_CHANGE` on `stdout` and Spanner `ExecuteSql` (`DATA_WRITE`) audit log. |
| `GET /api/orders/{order_id}` | Fetches order details and line items. Enforces HTTP `403` ownership check in `safe` mode. | Always emits `ORDER_ACCESS` with `is_cross_account_access` (`true`/`false`) plus Spanner read audit log. |
| `GET /api/users/{user_id}/pii` | Retrieves customer PII (`email`, `street_address`, `ssn_last4`, `loyalty_tier`). Enforces HTTP `403` in `safe` mode. | Always emits `PII_RECORD_ACCESS` with `is_cross_account_access` (`true`/`false`) plus Spanner read audit log. |
| `POST /api/simulate/{scenario}` | Runs async `httpx` attack bursts (`sqli`, `ato`, `idor`, `all`) via external allowlisted URL (Qwiklabs) or loopback (Argolis IAP). | Generates genuine `run.googleapis.com/stdout` and Cloud Spanner `cloudaudit.googleapis.com/data_access` logs. |
| `GET /api/alerts/feed` | Pulls bounded Cloud Monitoring alerts from Pub/Sub (`asla-alerts-sub`), upserts them into Spanner `alert_incidents`, and returns active incidents. | Gracefully handles empty-queue `DeadlineExceeded` and drops malformed payloads with `ALERT_FEED_MALFORMED_PAYLOAD`. |
| `GET /api/telemetry/recent` | Returns up to 250 recent structured security events from the in-memory ring buffer. | Supports immediate UI 2 telemetry inspection. |
| `POST /api/demo/reset` | Restores Spanner seed rows, deletes `alert_incidents`, and clears ATO windows and the telemetry ring buffer. | Emits `DEMO_RESET_COMPLETED`. |

### Cyber attack scenarios and telemetry signatures

Both the 30-day pre-generated BigQuery dataset and the live `/simulator`
traffic generator implement three structured attack scenarios:

| Scenario | Attack mechanics | Application and HTTP log signatures (`jsonPayload` / `httpRequest`) | Cloud Spanner Data Access Audit Log signatures (`protoPayload`) |
| :--- | :--- | :--- | :--- |
| **1. Injection Attacks (SQLi)** | Attacker probes `GET /api/products/search?q=` with quote fuzzing, boolean tautologies, `INFORMATION_SCHEMA` recon, and a 7-column `UNION ALL SELECT` dump matching `products` column types (`0.0` in column 5). | `user_agent` contains `sqlmap/1.8#stable`; `event_type = "SQL_EXECUTION_ERROR"` or abnormally high `row_count_returned`. | `methodName` is `ExecuteSql` or `ExecuteStreamingSql`; `protoPayload.request.sql` contains `OR '1'='1'`, `UNION ALL SELECT`, `INFORMATION_SCHEMA`, or `--`; failed probes log `status.code = 3` (`INVALID_ARGUMENT`). |
| **2. Authentication Failures and Account Takeover (ATO)** | Botnet runs 38 targeted failed logins (`POST /api/auth/login`) from `185.220.101.42` against VIP customer `user_id = 3072` (after low-volume recon), triggers `CREDENTIAL_STUFFING_DETECTED`, succeeds, and modifies account email and address (`POST /api/account/profile`). | Burst of `>= 20` `AUTH_FAILURE` events within 120s emitting `CREDENTIAL_STUFFING_DETECTED`, followed by `AUTH_SUCCESS` and `SENSITIVE_PROFILE_CHANGE`. | High-frequency `SELECT` queries on `users WHERE email = @email` followed by DML `UPDATE users SET email = ..., street_address = ... WHERE user_id = 3072`. |
| **3. Broken Access Control and IDOR** | Authenticated shopper `session_user_id = 1001` (`python-requests/2.32.0`) enumerates orders `90107..90160` (live burst `90120..90135`) and customer PII records belonging to other accounts. | `event_type` is `ORDER_ACCESS` or `PII_RECORD_ACCESS` with `is_cross_account_access = true` (`session_user_id != resource_owner_id`). | Sequential `ExecuteStreamingSql` queries scanning distinct `order_id` and `user_id` literals outside the caller's session scope. |

## Data schemas and infrastructure specification

### 1. Cloud Spanner operational schema (`data/spanner_schema.sql`)

Cloud Spanner (`asla-spanner-instance` / `thelook-sec-db`) stores five tables:

- **`users`:** `user_id`, `first_name`, `last_name`, `email`, `password_hash`,
  `loyalty_tier` (`STANDARD` or `VIP`), `street_address`, `city`, `country`,
  `ssn_last4`, `created_at`, `updated_at`.
- **`products`:** `product_id`, `name`, `category`, `brand`, `retail_price`,
  `department`, `sku`.
- **`orders`:** `order_id`, `user_id`, `status`, `order_total`,
  `shipping_address`, `created_at`, `delivered_at`.
- **`order_items`:** `order_item_id`, `order_id`, `product_id`, `user_id`,
  `sale_price`, `status`.
- **`alert_incidents`:** `incident_id` (`PRIMARY KEY`), `policy_name`, `state`,
  `summary`, `condition_name`, `resource_name`, `url`, `started_at`,
  `ended_at`, `received_at`.

### 2. BigQuery 30-day security log schema (`data/bigquery_schema.sql`)

The BigQuery dataset `asla_security_logs` contains 49,971 pre-generated rows
(16,657 1:1:1 correlated traces) spanning the trailing 30 days across three
base tables and one unified analytical view:

| Table or view | Description | Key columns |
| :--- | :--- | :--- |
| `asla_security_logs.app_security_events` | 30 days of structured Cloud Run application security events. | `event_timestamp`, `trace_id`, `severity`, `event_type`, `attack_category`, `http_method`, `request_path`, `query_string`, `http_status`, `client_ip`, `geo_country`, `user_agent`, `session_user_id`, `target_user_id`, `resource_owner_id`, `is_cross_account_access`, `target_order_id`, `error_message`, `raw_payload`. |
| `asla_security_logs.spanner_data_access_logs` | 30 days of simulated Cloud Spanner Data Access Audit Logs. | `event_timestamp`, `trace_id`, `log_name`, `service_name`, `method_name`, `principal_email`, `caller_ip`, `database_resource`, `sql_text`, `status_code`, `status_message`, `rows_returned`, `latency_ms`. |
| `asla_security_logs.http_request_logs` | 30 days of Cloud Run HTTP request logs. | `event_timestamp`, `trace_id`, `request_method`, `request_url`, `status`, `response_size_bytes`, `user_agent`, `remote_ip`, `latency_ms`. |
| `asla_security_logs.unified_security_telemetry` | Denormalized SQL view joining all three tables on `trace_id`. | Exposes `event_timestamp`, `trace_id`, `event_type`, `attack_category`, `client_ip`, `geo_country`, `user_agent`, `request_path`, `http_status`, `session_user_id`, `target_user_id`, `resource_owner_id`, `is_cross_account_access`, `target_order_id`, `spanner_method`, `spanner_sql_text`, `spanner_status_code`, `spanner_status_message`, `rows_returned`, and `latency_ms`. |

### 3. Cloud Spanner Data Access Audit Log configuration (`main.tf`)

To capture live SQL statements during Scenarios 2 and 3, `main.tf` configures
`google_project_iam_audit_config` for `spanner.googleapis.com` (`ADMIN_READ`,
`DATA_READ`, `DATA_WRITE`) and routes live logs into `asla-security-bucket` via
`asla-security-logs-sink` (same-project log bucket sinks require no
`writer_identity` IAM binding).

## Student lab walkthrough (3 scenarios)

The hands-on lab guides students through three progressive tasks. See
[docs/QWIKLABS.md](docs/QWIKLABS.md) (English) and
[docs/QWIKLABS_ko.md](docs/QWIKLABS_ko.md) (Korean) for the full student
guides, and [docs/demo-walkthrough.md](docs/demo-walkthrough.md) for the
complete instructor reference.

### Scenario 1: Threat hunting 30 days of logs with BigQuery Conversational Analytics

Open **BigQuery -> Agents -> Agent catalog -> My agents** (or **Studio ->
Conversational Analytics**), select the pre-provisioned **SOC Security Log
Analyst Agent** (`asla-soc-analyst-<hex>`), and click **Chat with agent** — or
start a direct conversation on `asla_security_logs.unified_security_telemetry`.

#### Step 1.1: Investigate SQL Injection (SQLi) attacks

1.  Enter the following prompt in Conversational Analytics:

    ```text
    Show me all logs from the last 30 days where spanner_sql_text contains SQL injection patterns like UNION SELECT, OR '1'='1', INFORMATION_SCHEMA, or comment characters (--), or where spanner_status_code is 3 (INVALID_ARGUMENT). Include client_ip, user_agent, spanner_sql_text, spanner_status_code, and rows_returned.
    ```

1.  Verify the generated query against the reference SQL:

    ```sql
    -- Purpose: Identify SQL injection reconnaissance and exfiltration in Spanner logs
    -- Target Engine: BigQuery (asla_security_logs.unified_security_telemetry)
    SELECT
      event_timestamp,
      client_ip,
      user_agent,
      request_path,
      spanner_sql_text,
      spanner_status_code,
      spanner_status_message,
      rows_returned
    FROM
      `YOUR_PROJECT_ID.asla_security_logs.unified_security_telemetry`
    WHERE
      REGEXP_CONTAINS(
        spanner_sql_text,
        r'(?i)(\bUNION\s+(ALL\s+)?SELECT\b|\bOR\s+[\x27"]?1[\x27"]?\s*=\s*[\x27"]?1|\bINFORMATION_SCHEMA\b|\bSPANNER_SYS\b|--|/\*)'
      )
      OR spanner_status_code = 3
    ORDER BY
      event_timestamp DESC;
    ```

1.  **Expected finding:** Attacker IP `45.155.205.109` (`sqlmap/1.8#stable`)
    triggered 5 `INVALID_ARGUMENT` (`status_code = 3`) probes, ran
    `INFORMATION_SCHEMA.TABLES` recon, and executed a 7-column
    `UNION ALL SELECT` payload against `users` (`0.0` in column 5) returning
    250 customer rows.

#### Step 1.2: Investigate Authentication Failures and Account Takeover (ATO)

1.  Ask Conversational Analytics:

    ```text
    Find IP addresses and target_user_id accounts in the last 30 days with at least 15 failed logins (AUTH_FAILURE) followed by a successful login (AUTH_SUCCESS) and a sensitive profile change (SENSITIVE_PROFILE_CHANGE). Show client_ip, geo_country, target_user_id, failed_logins, successful_logins, and profile_changes.
    ```

1.  Verify the reference SQL:

    ```sql
    -- Purpose: Correlate credential stuffing bursts with VIP account takeover
    -- Target Engine: BigQuery (asla_security_logs.unified_security_telemetry)
    SELECT
      client_ip,
      geo_country,
      target_user_id,
      COUNTIF(event_type = 'AUTH_FAILURE') AS failed_logins,
      COUNTIF(event_type = 'AUTH_SUCCESS') AS successful_logins,
      COUNTIF(event_type = 'SENSITIVE_PROFILE_CHANGE') AS profile_changes,
      MIN(event_timestamp) AS first_seen,
      MAX(event_timestamp) AS last_seen
    FROM
      `YOUR_PROJECT_ID.asla_security_logs.unified_security_telemetry`
    WHERE
      event_type IN ('AUTH_FAILURE', 'AUTH_SUCCESS', 'SENSITIVE_PROFILE_CHANGE')
    GROUP BY
      client_ip,
      geo_country,
      target_user_id
    HAVING
      failed_logins >= 15
      AND successful_logins >= 1
    ORDER BY
      failed_logins DESC;
    ```

1.  **Expected finding:** IP `185.220.101.42` (`NL`) executed 38 `AUTH_FAILURE`
    attempts against VIP customer `target_user_id = 3072` before succeeding and
    executing a Cloud Spanner DML `UPDATE users` profile takeover.

#### Step 1.3: Investigate Broken Access Control and IDOR

1.  Ask Conversational Analytics:

    ```text
    Which authenticated session_user_id accessed orders or PII records belonging to a different resource_owner_id (is_cross_account_access = true) in the past 30 days? Show session_user_id, client_ip, user_agent, total unauthorized requests, distinct victims scraped, and distinct orders scraped.
    ```

1.  Verify the reference SQL:

    ```sql
    -- Purpose: Detect horizontal privilege escalation (IDOR) across orders and PII
    -- Target Engine: BigQuery (asla_security_logs.unified_security_telemetry)
    SELECT
      session_user_id,
      client_ip,
      user_agent,
      COUNT(*) AS unauthorized_access_count,
      COUNT(DISTINCT resource_owner_id) AS distinct_victims_scraped,
      COUNT(DISTINCT target_order_id) AS distinct_orders_scraped
    FROM
      `YOUR_PROJECT_ID.asla_security_logs.unified_security_telemetry`
    WHERE
      is_cross_account_access = TRUE
      AND session_user_id IS NOT NULL
    GROUP BY
      session_user_id,
      client_ip,
      user_agent
    ORDER BY
      unauthorized_access_count DESC;
    ```

1.  **Expected finding:** Authenticated shopper `session_user_id = 1001`
    (`198.51.100.77`, `python-requests/2.32.0`) executed 94 unauthorized
    requests (54 distinct orders and 40 PII lookups) across 42 victim accounts.

### Scenario 2: Creating real-time Log-Based Alerts in Cloud Logging using LQL

Open **Cloud Logging -> Logs Explorer** and create two real-time Log-based
Alerts connected to the Terraform-provisioned Pub/Sub notification channel
**`asla-simulator-alerts-pubsub`**.

#### Step 2.1: Create Log-Based Alert #1 (`asla-webapp-ato-idor-alert`)

```lql
resource.type="cloud_run_revision"
resource.labels.service_name="asla-web-app"
(
  jsonPayload.event_type="CREDENTIAL_STUFFING_DETECTED"
  OR jsonPayload.event_type="SENSITIVE_PROFILE_CHANGE"
  OR (
    jsonPayload.event_type=("ORDER_ACCESS" OR "PII_RECORD_ACCESS")
    AND jsonPayload.is_cross_account_access=true
  )
)
```

#### Step 2.2: Create Log-Based Alert #2 (`asla-spanner-sqli-audit-alert`)

```lql
log_id("cloudaudit.googleapis.com/data_access")
protoPayload.serviceName="spanner.googleapis.com"
protoPayload.methodName=(
  "google.spanner.v1.Spanner.ExecuteSql"
  OR "google.spanner.v1.Spanner.ExecuteStreamingSql"
)
(
  protoPayload.request.sql =~ "(?i)(\\bUNION\\s+(ALL\\s+)?SELECT\\b|\\bOR\\s+['\"]?1['\"]?\\s*=\\s*['\"]?1|\\bINFORMATION_SCHEMA\\b|\\bSPANNER_SYS\\b|--|/\\*)"
  OR protoPayload.status.code = 3
)
```

### Scenario 3: Generating live attack logs and verifying alerts

1.  Open **UI 2 (`/simulator`)** from the Qwiklabs **Student Visible Outputs**
    panel (`attack_simulator_url`).
1.  Trigger **SQL Injection Burst**, **Credential Stuffing & ATO**, and
    **Broken Access Control & IDOR** (or click **Run Full Chain**).
1.  Inspect the live HTTP/SQL output and structured JSON stream inside
    `/simulator`, verify both LQL queries in **Logs Explorer** (Last 15
    minutes), and confirm fired incidents in **Cloud Monitoring -> Alerting ->
    Incidents** and in `/simulator`'s **Live Cloud Monitoring Alert Feed** by
    clicking **Pull Live Alerts**.

## Repository structure

```text
.
├── README.md                    # Specification, architecture, and overview
├── README.svg                   # Compiled Google Cloud architecture diagram
├── .nav.yml                     # MkDocs navigation configuration
├── qwiklabs.yaml                # Qwiklabs V2 environment and IAM roles
├── runtime.yaml                 # Qwiklabs Terraform 1.15.6 runtime spec
├── main.tf                      # Spanner, Audit Logs, Log Analytics, BQ, Data Agent, Pub/Sub, Cloud Run
├── variables.tf                 # Typed Terraform input variables
├── providers.tf                 # Pinned Terraform provider declarations
├── outputs.tf                   # URLs, dataset IDs, Data Agent ID, alert channel
├── .terraform.lock.hcl          # Multi-platform Terraform provider lockfile
├── buildtest.dockerfile         # Kokoro presubmit validation container
├── docs/                        # Architecture, walkthrough, FAQ, and bilingual lab manuals
├── app/                         # Cloud Run FastAPI service, UI 1 (/shop), UI 2 (/simulator), unit tests
├── data/                        # Spanner DDL, BigQuery DDL, and deploy-time batch seeders
└── scripts/                     # Build, seed-job execution, Qwiklabs bundle, and test scripts
```

## Getting started

> [!NOTE]
>
> In a pre-provisioned **Qwiklabs** session, Qwiklabs runs Terraform and the
> deploy-time seeding job automatically when you click **Start Lab**. Open
> `shopping_mall_url` and `attack_simulator_url` directly from the **Student
> Visible Outputs** panel.

### Prerequisites for standalone deployment

Verify these prerequisites before deploying from a local workstation:

- A Google Cloud project with billing enabled.
- [Google Cloud CLI (`gcloud`)](https://cloud.google.com/sdk/docs/install)
  installed and authenticated.
- [Terraform](https://developer.hashicorp.com/terraform/install) (`1.15.6` or
  newer) installed.

### Deploy infrastructure with Terraform

1.  Authenticate your Google Cloud account and Application Default Credentials:

    ```bash
    gcloud auth login
    gcloud auth application-default login
    ```

1.  Set your target Google Cloud project:

    ```bash
    gcloud config set project YOUR_PROJECT_ID
    ```

    > [!IMPORTANT]
    >
    > When deploying in an internal Google **Argolis** environment where
    > `allUsers` IAM bindings are restricted by organization policy, enable
    > Cloud Run built-in Identity-Aware Proxy (IAP):
    >
    > ```bash
    > export TF_VAR_argolis="true"
    > ```

1.  Initialize and apply the Terraform configuration:

    ```bash
    terraform init
    terraform apply \
      -var="gcp_project_id=$(gcloud config get-value project)" \
      -var="gcp_region=us-central1" \
      -var="gcp_zone=us-central1-a"
    ```

1.  Retrieve the deployed URLs, BigQuery dataset IDs, and Data Agent ID:

    ```bash
    terraform output shopping_mall_url
    terraform output attack_simulator_url
    terraform output bigquery_dataset_id
    terraform output data_agent_id
    ```

## References

- **Cloud Spanner Audit Logging:**
  <https://cloud.google.com/spanner/docs/audit-logging>
- **Cloud Logging Log Analytics and Linked BigQuery Datasets:**
  <https://cloud.google.com/logging/docs/analyze/query-and-view>
- **BigQuery Conversational Analytics:**
  <https://cloud.google.com/bigquery/docs/conversational-analytics>
- **Companion Reference Projects in `cloud-solutions/the-repo`:**
    - `projects/dual-graph-system-of-action` (two-tab bilingual Cloud Run UI and
      Qwiklabs V2 / Argolis IAP Terraform pattern)
    - `projects/agentic-knowledge-catalog` (Gemini Data Analytics API
      enablement)
