-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     http://www.apache.org/licenses/LICENSE-2.0
--
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.

-- Reference BigQuery DDL for the 30-day historical security log dataset.
-- Terraform provisions these tables and view automatically in main.tf.

CREATE TABLE IF NOT EXISTS `YOUR_PROJECT_ID.asla_security_logs.app_security_events` (
  event_timestamp TIMESTAMP NOT NULL,
  trace_id STRING NOT NULL,
  severity STRING NOT NULL,
  event_type STRING NOT NULL,
  attack_category STRING NOT NULL,
  http_method STRING NOT NULL,
  request_path STRING NOT NULL,
  query_string STRING,
  http_status INT64 NOT NULL,
  client_ip STRING NOT NULL,
  geo_country STRING NOT NULL,
  user_agent STRING NOT NULL,
  session_user_id INT64,
  target_user_id INT64,
  resource_owner_id INT64,
  is_cross_account_access BOOL NOT NULL,
  target_order_id INT64,
  error_message STRING,
  raw_payload STRING
);

CREATE TABLE IF NOT EXISTS `YOUR_PROJECT_ID.asla_security_logs.spanner_data_access_logs` (
  event_timestamp TIMESTAMP NOT NULL,
  trace_id STRING NOT NULL,
  log_name STRING NOT NULL,
  service_name STRING NOT NULL,
  method_name STRING NOT NULL,
  principal_email STRING NOT NULL,
  caller_ip STRING NOT NULL,
  database_resource STRING NOT NULL,
  sql_text STRING NOT NULL,
  status_code INT64 NOT NULL,
  status_message STRING,
  rows_returned INT64,
  latency_ms FLOAT64 NOT NULL
);

CREATE TABLE IF NOT EXISTS `YOUR_PROJECT_ID.asla_security_logs.http_request_logs` (
  event_timestamp TIMESTAMP NOT NULL,
  trace_id STRING NOT NULL,
  request_method STRING NOT NULL,
  request_url STRING NOT NULL,
  status INT64 NOT NULL,
  response_size_bytes INT64 NOT NULL,
  user_agent STRING NOT NULL,
  remote_ip STRING NOT NULL,
  latency_ms FLOAT64 NOT NULL
);

CREATE OR REPLACE VIEW `YOUR_PROJECT_ID.asla_security_logs.unified_security_telemetry` AS
SELECT
  a.event_timestamp,
  a.trace_id,
  a.severity,
  a.event_type,
  a.attack_category,
  a.http_method,
  a.request_path,
  a.query_string,
  a.http_status,
  a.client_ip,
  a.geo_country,
  a.user_agent,
  a.session_user_id,
  a.target_user_id,
  a.resource_owner_id,
  a.is_cross_account_access,
  a.target_order_id,
  a.error_message,
  h.request_url,
  h.response_size_bytes,
  s.method_name AS spanner_method,
  s.sql_text AS spanner_sql_text,
  s.status_code AS spanner_status_code,
  s.status_message AS spanner_status_message,
  s.rows_returned,
  COALESCE(s.latency_ms, h.latency_ms) AS latency_ms
FROM `YOUR_PROJECT_ID.asla_security_logs.app_security_events` AS a
LEFT JOIN `YOUR_PROJECT_ID.asla_security_logs.http_request_logs` AS h
  ON a.trace_id = h.trace_id
LEFT JOIN `YOUR_PROJECT_ID.asla_security_logs.spanner_data_access_logs` AS s
  ON a.trace_id = s.trace_id;
