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

# =============================================================================
# Project Aegis - OSS Stack (Managed Apache Kafka + Dataproc Enterprise PySpark)
# =============================================================================

module "base_platform" {
  source = "../../modules/base_platform"

  project_id          = var.project_id
  region              = var.region
  zone                = var.zone
  environment         = var.environment
  authorized_invokers = var.authorized_invokers

  stack_type            = "oss"
  ingestion_type        = "kafka"
  pipeline_engine       = "dataproc"
  kafka_cluster_id      = module.stack_oss.kafka_cluster_id
  kafka_topic_id        = module.stack_oss.kafka_topic_id
  kafka_brokers         = module.stack_oss.kafka_brokers
  deps_bucket           = module.stack_oss.dataproc_deps_bucket
  staging_bucket        = module.stack_oss.dataproc_deps_bucket
  dataproc_cluster_name = module.stack_oss.dataproc_cluster_name
}

module "stack_oss" {
  source = "../../modules/stack_oss"

  project_id            = module.base_platform.enabled_project_id
  region                = var.region
  environment           = var.environment
  subnet_id             = module.base_platform.subnet_id
  service_account_email = module.base_platform.service_account_email
  bigtable_instance_id  = module.base_platform.bigtable_instance_id
  bigquery_dataset_id   = module.base_platform.bigquery_dataset_id
}
