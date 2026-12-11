# Agentic Security Log Analytics with BigQuery Conversational Analytics

<!-- markdownlint-disable MD033 -->

## Overview

In this hands-on lab, you investigate 30 days of historical security telemetry
using **BigQuery Conversational Analytics**, author real-time **Cloud Logging
Log-based Alerts** using Logging Query Language (LQL), and trigger live cyber
attacks against a **Cloud Run** e-commerce storefront backed by **Cloud
Spanner**.

Modern Security Operations Center (SOC) teams must correlate signals across
three distinct tiers: web application logs, HTTP access logs, and database
**Data Access Audit Logs**. This lab demonstrates how to unify historical log
forensics with real-time detection and closed-loop incident verification on
Google Cloud.

| Component | Google Cloud service | Role in this lab |
| :--- | :--- | :--- |
| **Storefront & Simulator** | Cloud Run (`asla-web-app`) | Hosts UI 1 (`/shop`) and UI 2 (`/simulator`) with `vuln` and `safe` modes. |
| **Operational Database** | Cloud Spanner (`thelook-sec-db`) | Stores `users`, `products`, `orders`, `order_items`, and `alert_incidents`; emits Data Access Audit Logs. |
| **Historical Telemetry** | BigQuery (`asla_security_logs`) | Holds 30 days (~50,000 rows) of correlated logs exposed via `unified_security_telemetry`. |
| **Agentic Threat Hunting** | BigQuery Conversational Analytics | Pre-provisioned SOC Data Agent (`asla-soc-analyst-*`) grounded on the unified telemetry view. |
| **Live Detection & Feed** | Cloud Logging, Cloud Monitoring & Pub/Sub | Routes live logs to `asla_live_logs`, evaluates LQL alerts, and publishes incidents to `asla-simulator-alerts-pubsub`. |

## What you'll learn

In this lab, you learn how to perform the following tasks:

- Hunt 30 days of SQL Injection (SQLi), Account Takeover (ATO), and IDOR
  telemetry using natural language in BigQuery Conversational Analytics.
- Inspect Cloud Spanner Data Access Audit Logs (`protoPayload.request.sql` and
  `protoPayload.status.code`) in Cloud Logging Logs Explorer.
- Create real-time Log-based Alerts in Cloud Logging using LQL and attach a
  Pub/Sub notification channel.
- Trigger live SQLi, ATO, and IDOR bursts from the Cloud Run Attack Simulator
  and verify incidents in Cloud Monitoring and UI 2 (`/simulator`).
- Compare Vulnerable Mode (`vuln`) against Hardened Mode (`safe`) controls.

## Setup and requirements

<ql-infobox>
Sign into the Google Cloud Console in an incognito browser window using the
temporary student credentials provided in the Qwiklabs control panel.
</ql-infobox>

<ql-warningbox>
Do not use your personal Google Cloud account for this lab. Using a personal
account may incur charges and prevents access to pre-provisioned lab resources.
</ql-warningbox>

### Verify pre-provisioned outputs

After clicking **Start Lab**, note the following values in the Qwiklabs
**Student Visible Outputs** panel:

| Output label | Value |
| :--- | :--- |
| **Google Cloud Project ID** | <ql-variable key="project_0.startup_script.gcp_project_id" placeholder="YOUR_PROJECT_ID"></ql-variable> |
| **Google Cloud Region** | <ql-variable key="project_0.startup_script.gcp_region" placeholder="us-central1"></ql-variable> |
| **TheLook Shopping Mall URL (UI 1)** | <ql-variable key="project_0.startup_script.shopping_mall_url" placeholder="https://asla-web-app.../shop"></ql-variable> |
| **Red Team Attack Simulator URL (UI 2)** | <ql-variable key="project_0.startup_script.attack_simulator_url" placeholder="https://asla-web-app.../simulator"></ql-variable> |
| **Conversational Analytics Data Agent ID** | <ql-variable key="project_0.startup_script.data_agent_id" placeholder="asla-soc-analyst-..."></ql-variable> |

## Task 1. Hunt 30 days of historical threats with BigQuery Conversational Analytics

In this task, you query the pre-seeded 30-day security dataset using natural
language in **BigQuery Studio** to uncover three historical cyber attacks.

### Step 1.1: Investigate SQL Injection (SQLi) attacks

1.  In the Google Cloud Console **Navigation menu**, select **BigQuery**.
1.  In the left navigation panel, open **Agents** > **Agent catalog** >
    **My agents** (or **Studio** > **Conversational Analytics** in older
    console views) and select the pre-configured **SOC Security Log Analyst
    Agent** (`asla-soc-analyst-*`), then click **Chat with agent**. If the
    agent does not appear yet, click **New chat** and select
    `asla_security_logs.unified_security_telemetry`.
1.  Submit the following natural-language prompt:

    ```text
    Show me all logs from the last 30 days where spanner_sql_text contains SQL injection patterns like UNION SELECT, OR '1'='1', INFORMATION_SCHEMA, or comment characters (--), or where spanner_status_code is 3 (INVALID_ARGUMENT). List client_ip, user_agent, spanner_sql_text, spanner_status_code, and rows_returned.
    ```

1.  Inspect the generated SQL and returned rows. Confirm that attacker IP
    `45.155.205.109` (`sqlmap/1.8#stable`) triggered `spanner_status_code = 3`
    fuzzing errors, queried `INFORMATION_SCHEMA.TABLES`, and executed a
    7-column `UNION ALL SELECT` against `users` returning `250` rows.

### Step 1.2: Investigate Authentication Failures and Account Takeover (ATO)

1.  In the same Conversational Analytics session, submit the next prompt:

    ```text
    Find IP addresses and target_user_id accounts in the last 30 days with at least 15 failed logins (AUTH_FAILURE) followed by a successful login (AUTH_SUCCESS) and a sensitive profile change (SENSITIVE_PROFILE_CHANGE). Show client_ip, geo_country, target_user_id, failed_logins, successful_logins, and profile_changes.
    ```

1.  Confirm the returned row identifies attacker IP `185.220.101.42` (`NL`),
    VIP account `target_user_id = 3072`, `38` failed logins, `1` successful
    login, and `1` sensitive profile change.

### Step 1.3: Investigate Broken Access Control and IDOR

1.  Submit the third prompt to identify horizontal privilege escalation:

    ```text
    Which authenticated session_user_id accessed orders or PII records belonging to a different resource_owner_id (is_cross_account_access = true) in the past 30 days? Show session_user_id, client_ip, user_agent, total unauthorized requests, distinct victims scraped, and distinct orders scraped.
    ```

1.  Confirm that `session_user_id = 1001` (`198.51.100.77`,
    `python-requests/2.32.0`) executed `94` unauthorized cross-account requests
    (`54` orders and `40` PII lookups) across `42` distinct victim accounts.

<!-- markdownlint-disable MD013 -->
<ql-multiple-choice-probe answerindex="1" optiontitles='["status_code = 0 (OK)", "status_code = 3 (INVALID_ARGUMENT)", "status_code = 7 (PERMISSION_DENIED)", "status_code = 14 (UNAVAILABLE)"]' shuffle stem="Which Cloud Spanner gRPC status code appears in Data Access Audit Logs when SQL injection quote fuzzing triggers a SQL syntax error?">
</ql-multiple-choice-probe>
<!-- markdownlint-enable MD013 -->

## Task 2. Create real-time Log-Based Alerts in Cloud Logging

Now that you identified the historical attack patterns, create two real-time
**Log-based Alerts** in **Cloud Logging** so live attacks open Cloud Monitoring
incidents and publish notifications to the **Pub/Sub** alert feed.

### Step 2.1: Create the Web Application ATO and IDOR alert

1.  In the **Navigation menu**, select **Logging** > **Logs Explorer**.
1.  Paste the following LQL query into the query editor:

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

1.  Click **Create alert** in the Logs Explorer toolbar and configure the
    alert policy fields:

    | Field | Value |
    | :--- | :--- |
    | **Alert Policy Name** | `asla-webapp-ato-idor-alert` |
    | **Time between notifications** | `5 min` |
    | **Incident autoclose duration** | `30 min` |
    | **Notification Channels** | `asla-simulator-alerts-pubsub` |

1.  Click **Save**.

### Step 2.2: Create the Cloud Spanner SQL Injection audit alert

1.  Clear the Logs Explorer query box and paste the following LQL query
    targeting Cloud Spanner **Data Access Audit Logs**:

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

1.  Click **Create alert** and configure the policy:

    | Field | Value |
    | :--- | :--- |
    | **Alert Policy Name** | `asla-spanner-sqli-audit-alert` |
    | **Time between notifications** | `5 min` |
    | **Incident autoclose duration** | `30 min` |
    | **Notification Channels** | `asla-simulator-alerts-pubsub` |

1.  Click **Save**.

<!-- markdownlint-disable MD013 -->
<ql-multiple-choice-probe answerindex="2" optiontitles='["roles/viewer", "roles/logging.viewer", "roles/logging.privateLogViewer", "roles/spanner.databaseReader"]' shuffle stem="Which IAM role is required to view Cloud Spanner Data Access Audit Logs (cloudaudit.googleapis.com/data_access) in Logs Explorer?">
</ql-multiple-choice-probe>
<!-- markdownlint-enable MD013 -->

## Task 3. Execute live simulated attacks and verify real-time alerts

In this task, you run live cyber attack bursts from **UI 2 (`/simulator`)** and
confirm real-time detection across Cloud Logging, Cloud Monitoring, and the
application's Pub/Sub alert feed.

1.  Open the **Red Team Attack Simulator URL (UI 2)** from **Student Visible
    Outputs**.
1.  Verify that **Target Mode** displays `vuln`.
1.  Click **Run Full Chain** (or launch **SQL Injection Burst**, **Credential
    Stuffing & ATO**, and **Broken Access Control & IDOR** individually).
1.  Inspect the **Live Outbound HTTP & Spanner SQL Report** panel and confirm:
    - The quote fuzz probe returns `HTTP 500` while the 7-column
      `UNION ALL SELECT` dump returns `HTTP 200`.
    - The ATO burst sends 25 failed logins, emits
      `CREDENTIAL_STUFFING_DETECTED`, logs into VIP `3072`, and runs a DML
      `UPDATE users` profile change.
    - The IDOR burst returns cross-account orders (`90120..90135`) and PII for
      users `2048` and `3072`.
1.  Return to **Cloud Logging** > **Logs Explorer**, set the time range to
    **Last 15 minutes**, and run both LQL queries from Task 2 to confirm live
    matching entries.
1.  In the **Navigation menu**, select **Monitoring** > **Alerting** >
    **Incidents** and verify that **`asla-webapp-ato-idor-alert`** and
    **`asla-spanner-sqli-audit-alert`** opened active incidents (allow 1–2
    minutes for alert evaluation).
1.  Return to **UI 2 (`/simulator`)** and click **Pull Live Alerts** to confirm
    both incidents stream in from Pub/Sub and persist in Cloud Spanner.

## Task 4. Validate Hardened Mode remediation

In this task, you compare Vulnerable Mode against Hardened Mode (`safe`) to
verify application-layer security controls.

1.  In **UI 2 (`/simulator`)**, click **Reset Demo Data** in the top navigation
    bar and confirm so VIP customer `3072` and per-IP login counters start from
    a clean baseline.
1.  Click **Target Mode: vuln** to switch to **Target Mode: safe**.
1.  Click **Run Full Chain** again and observe the responses:
    - **SQLi:** Parameterized `@q` queries return `HTTP 200` with zero leaked
      `users` rows and zero syntax errors.
    - **ATO:** Per-IP login rate limiting returns `HTTP 429` after 5 failures,
      and the unauthenticated profile edit returns `HTTP 403`.
    - **IDOR:** Ownership validation returns `HTTP 403` on cross-account orders
      and PII endpoints.

<!-- markdownlint-disable MD013 -->
<ql-multiple-choice-probe answerindex="0" optiontitles='["Pub/Sub notification channel pulled outbound by Cloud Run and persisted in Cloud Spanner", "Direct unauthenticated HTTP webhook stored in container memory", "Manual CSV export from Cloud Logging", "VPC Flow Logs polling"]' shuffle stem="Which architecture delivers Cloud Monitoring alert notifications to UI 2 (/simulator) across both public Cloud Run deployments and IAP-protected Cloud Run environments?">
</ql-multiple-choice-probe>
<!-- markdownlint-enable MD013 -->

## Congratulations

You hunted 30 days of historical SQLi, ATO, and IDOR attacks with **BigQuery
Conversational Analytics**, authored real-time LQL **Log-based Alerts** over
application and **Cloud Spanner Data Access Audit Logs**, verified live
incidents in **Cloud Monitoring** and Pub/Sub, and validated **Hardened Mode**
defenses.
