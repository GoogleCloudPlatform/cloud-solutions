# Demo Walkthrough and Reference Queries

Use this walkthrough to demonstrate all three scenarios end-to-end and verify
expected outputs against the pre-seeded dataset and live simulator bursts.

## Scenario 1: 30-day historical threat hunting in BigQuery

Open **BigQuery -> Agents -> Agent catalog -> My agents** (or **Studio ->
Conversational Analytics**) and select the **SOC Security Log Analyst Agent**
(`asla-soc-analyst-<hex>`), then click **Chat with agent**. If you prefer
stateless chat, select `asla_security_logs.unified_security_telemetry` directly.

### 1.1 SQL Injection (SQLi)

**Prompt:**

```text
Show me all logs from the last 30 days where spanner_sql_text contains SQL injection patterns like UNION SELECT, OR '1'='1', INFORMATION_SCHEMA, or comment characters (--), or where spanner_status_code is 3 (INVALID_ARGUMENT). List client_ip, user_agent, spanner_sql_text, spanner_status_code, and rows_returned.
```

**Reference SQL:**

```sql
-- Purpose: Identify SQLi fuzzing, schema recon, and UNION ALL exfiltration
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

**Expected output:** 12 matching rows from `client_ip = 45.155.205.109`
(`sqlmap/1.8#stable`), including 5 rows with `spanner_status_code = 3`, 3
tautologies, 2 `INFORMATION_SCHEMA` queries, and 2 seven-column
`UNION ALL SELECT ... FROM users` queries (`rows_returned = 250` on the full
dump).

### 1.2 Authentication Failures and Account Takeover (ATO)

**Prompt:**

```text
Find IP addresses and target_user_id accounts in the last 30 days with at least 15 failed logins (AUTH_FAILURE) followed by a successful login (AUTH_SUCCESS) and a sensitive profile change (SENSITIVE_PROFILE_CHANGE).
```

**Reference SQL:**

```sql
-- Purpose: Correlate targeted credential stuffing bursts with VIP ATO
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

**Expected output:** 1 row showing `client_ip = 185.220.101.42`,
`geo_country = NL`, `target_user_id = 3072`, `failed_logins = 38`,
`successful_logins = 1`, `profile_changes = 1`.

### 1.3 Broken Access Control and IDOR

**Prompt:**

```text
Which authenticated session_user_id accessed orders or PII belonging to a different resource_owner_id (is_cross_account_access = true) in the past 30 days? Show session_user_id, client_ip, user_agent, unauthorized count, distinct victims, and distinct orders.
```

**Reference SQL:**

```sql
-- Purpose: Quantify horizontal privilege escalation (IDOR) scraping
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

**Expected output:** 1 row showing `session_user_id = 1001`,
`client_ip = 198.51.100.77`, `user_agent = python-requests/2.32.0`,
`unauthorized_access_count = 94`, `distinct_victims_scraped = 42`,
`distinct_orders_scraped = 54`.

## Scenario 2: Real-time Cloud Logging LQL Log-Based Alerts

In **Cloud Logging -> Logs Explorer**, create two Log-based Alerts and attach
the pre-configured Pub/Sub notification channel
**`asla-simulator-alerts-pubsub`**.

### Alert #1: `asla-webapp-ato-idor-alert`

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

### Alert #2: `asla-spanner-sqli-audit-alert`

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

## Scenario 3: Live attack simulation and Hardened Mode comparison

1.  Open **UI 2 (`/simulator`)** in **Vulnerable Mode (`vuln`)** and click
    **Run Full Chain**.
1.  Observe the live HTTP status codes (500 on quote fuzz, 200 on 7-column
    `UNION ALL` dump, 25 failed logins + `CREDENTIAL_STUFFING_DETECTED` + VIP
    `3072` profile update, and 16 cross-account orders + 2 PII scrapes).
1.  Verify both LQL queries in **Cloud Logging -> Logs Explorer** (Last 15
    minutes), check **Cloud Monitoring -> Alerting -> Incidents**, and click
    **Pull Live Alerts** in `/simulator` to see the Pub/Sub incidents persisted
    in Spanner.
1.  Click **Reset Demo Data** to restore VIP `user_id = 3072`, clear stored
    alert incidents, and reset per-IP login failure counters.
1.  Toggle to **Hardened Mode (`safe`)** and re-run **Run Full Chain** to show
    parameterized SQL neutralizing SQLi, HTTP `429` stopping brute force, and
    HTTP `403` blocking unauthenticated profile updates and IDOR.
