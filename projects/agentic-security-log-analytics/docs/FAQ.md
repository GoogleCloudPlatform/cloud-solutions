# Instructor FAQ

## Q1: Why does this lab use a hybrid BigQuery + Cloud Logging architecture?

Cloud Logging enforces two platform invariants: you cannot write synthetic
entries into reserved `cloudaudit.googleapis.com/*` log streams, and backdated
entries across a 30-day lookback window are dropped or delayed. Seeding 30 days
of correlated telemetry directly into BigQuery (`asla_security_logs`) via the
deploy-time Cloud Run Job (`asla-seed-job`) makes Scenario 1 immediately
queryable, while live Cloud Run and Cloud Spanner Data Access Audit Logs flow
through Cloud Logging into `asla-security-bucket` (`asla_live_logs`) and Cloud
Monitoring for Scenarios 2 and 3.

## Q2: Why do students need `roles/logging.privateLogViewer`?

Basic IAM roles (`roles/viewer` and `roles/logging.viewer`) intentionally hide
**Data Access Audit Logs** (`cloudaudit.googleapis.com/data_access`) because
they contain request payloads, caller identities, and SQL statements. Without
`roles/logging.privateLogViewer` in `qwiklabs.yaml`, Logs Explorer returns zero
Spanner audit entries during Scenarios 2 and 3.

## Q3: Why does Cloud Spanner log two entries for `ExecuteStreamingSql`?

Python's `google-cloud-spanner` client calls `ExecuteStreamingSql` for snapshot
reads. For valid queries, Cloud Spanner's Data Access audit logger emits an
initial entry (`operation.first = true`) with `protoPayload.request.sql` and a
closing entry (`operation.last = true`) with `protoPayload.request` cleared.
When a quote-fuzz probe triggers a SQL parse error (`INVALID_ARGUMENT`),
`ExecuteStreamingSql` returns gRPC status code `3` to the application (logged
as `SQL_EXECUTION_ERROR` on `run.googleapis.com/stdout`), while the Spanner
audit record may leave `protoPayload.request` and `protoPayload.status` empty.
Alert #2 still fires reliably on the tautology, `INFORMATION_SCHEMA`, and
`UNION ALL SELECT` probes via `protoPayload.request.sql` while retaining the
defensive `protoPayload.status.code = 3` clause.

## Q4: Why use a Pub/Sub notification channel instead of a direct webhook?

In CE Argolis environments (`TF_VAR_argolis="true"`), Cloud Run enables
built-in Identity-Aware Proxy (IAP). Cloud Monitoring webhook notification
channels do not mint IAP-scoped OIDC tokens and fail with `302`/`401` errors.
Using a Cloud Monitoring **Pub/Sub** channel (`asla-simulator-alerts-pubsub`)
lets Cloud Run pull alerts outbound using its own IAM service account
(`asla-app-sa`) and persist them into Cloud Spanner (`alert_incidents`), giving
identical behavior in both Qwiklabs and Argolis across container restarts.

## Q5: Is the intentionally vulnerable SQLi endpoint safe on public Qwiklabs URLs?

Yes. `/api/products/search` executes strictly inside a **read-only Cloud Spanner
snapshot (`database.snapshot()`)** with a 5-second timeout and a Python-side
250-row iteration cap. Even in `vuln` mode, injected SQL cannot execute DML
(`INSERT`, `UPDATE`, `DELETE`) or DDL statements against the database, and the
ephemeral Qwiklabs project contains only synthetic `thelook` demo fixtures.

## Q6: What if BigQuery Studio Conversational Analytics cannot open the Data Agent?

Terraform provisions `google_gemini_data_analytics_data_agent.soc_analyst` with
`published_context` and grants `user_0` both
`roles/geminidataanalytics.dataAgentUser` and
`roles/geminidataanalytics.dataAgentStatelessUser`. If a specific Qwiklabs
region or tenant delays agent discovery, students can open
`asla_security_logs.unified_security_telemetry` directly in BigQuery Studio
Conversational Analytics (stateless chat) or run the reference SQL queries in
`docs/demo-walkthrough.md`.

## Q7: Why does Argolis loopback mode omit per-request `run.googleapis.com/requests` logs?

When `ENABLE_IAP=true`, `/simulator` dispatches attack bursts to
`http://127.0.0.1:$PORT` so IAP does not intercept internal self-calls. Those
sub-requests bypass Google Front End (so only the outer `POST /api/simulate/*`
request appears in `run.googleapis.com/requests`), but they generate 100%
authentic `run.googleapis.com/stdout` security events and authentic Cloud
Spanner `cloudaudit.googleapis.com/data_access` audit logs, triggering both
LQL alert policies identically to Qwiklabs.
