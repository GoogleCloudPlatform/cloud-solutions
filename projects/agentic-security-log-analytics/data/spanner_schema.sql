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

CREATE TABLE users (
  user_id INT64 NOT NULL,
  first_name STRING(100) NOT NULL,
  last_name STRING(100) NOT NULL,
  email STRING(255) NOT NULL,
  password_hash STRING(255) NOT NULL,
  loyalty_tier STRING(32) NOT NULL,
  street_address STRING(255) NOT NULL,
  city STRING(100) NOT NULL,
  country STRING(100) NOT NULL,
  ssn_last4 STRING(4) NOT NULL,
  created_at TIMESTAMP NOT NULL,
  updated_at TIMESTAMP NOT NULL
) PRIMARY KEY (user_id);

CREATE TABLE products (
  product_id INT64 NOT NULL,
  name STRING(255) NOT NULL,
  category STRING(100) NOT NULL,
  brand STRING(100) NOT NULL,
  retail_price FLOAT64 NOT NULL,
  department STRING(64) NOT NULL,
  sku STRING(64) NOT NULL
) PRIMARY KEY (product_id);

CREATE TABLE orders (
  order_id INT64 NOT NULL,
  user_id INT64 NOT NULL,
  status STRING(32) NOT NULL,
  order_total FLOAT64 NOT NULL,
  shipping_address STRING(255) NOT NULL,
  created_at TIMESTAMP NOT NULL,
  delivered_at TIMESTAMP
) PRIMARY KEY (order_id);

CREATE TABLE order_items (
  order_item_id INT64 NOT NULL,
  order_id INT64 NOT NULL,
  product_id INT64 NOT NULL,
  user_id INT64 NOT NULL,
  sale_price FLOAT64 NOT NULL,
  status STRING(32) NOT NULL
) PRIMARY KEY (order_item_id);

CREATE TABLE alert_incidents (
  incident_id STRING(128) NOT NULL,
  policy_name STRING(255) NOT NULL,
  state STRING(32) NOT NULL,
  summary STRING(1024) NOT NULL,
  condition_name STRING(255),
  resource_name STRING(512),
  url STRING(512),
  started_at TIMESTAMP,
  ended_at TIMESTAMP,
  received_at TIMESTAMP NOT NULL
) PRIMARY KEY (incident_id);
