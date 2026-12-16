#!/bin/bash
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

# Script to run Iceberg conversion job on Managed Spark Serverless

set -euo pipefail

# Default values from Terraform
if [ -d "terraform/target-environment" ]; then
  # Ignore missing Terraform state or outputs so callers can override values via CLI flags.
  TF_TARGET_PROJECT=$(terraform -chdir="terraform/target-environment" output -raw project_id 2>/dev/null || true)
  TF_BRONZE_BUCKET=$(terraform -chdir="terraform/target-environment" output -raw bronze_bucket 2>/dev/null || true)
  TF_SILVER_BUCKET=$(terraform -chdir="terraform/target-environment" output -raw silver_bucket 2>/dev/null || true)
  TF_METASTORE_ID=$(terraform -chdir="terraform/target-environment" output -raw metastore_id 2>/dev/null || true)
  TF_DATAPROC_SA=$(terraform -chdir="terraform/target-environment" output -raw dataproc_service_account 2>/dev/null || true)
  TF_SUBNET=$(terraform -chdir="terraform/target-environment" output -raw subnet_name 2>/dev/null || true)
  TF_REGION=$(terraform -chdir="terraform/target-environment" output -raw region 2>/dev/null || true)
fi

# Variables with precedence: Flag -> TF Output -> Default
TARGET_PROJECT="${TF_TARGET_PROJECT:-}"
BRONZE_BUCKET="${TF_BRONZE_BUCKET:-}"
SILVER_BUCKET="${TF_SILVER_BUCKET:-}"
METASTORE_ID="${TF_METASTORE_ID:-}"
DATAPROC_SA="${TF_DATAPROC_SA:-}"
SUBNET="${TF_SUBNET:-}"
REGION="${TF_REGION:-}"
SCRIPTS_DIR="scripts"

require_arg() {
  if [ "$#" -lt 2 ] || [ -z "$2" ]; then
    echo "Error: Missing value for $1" >&2
    exit 1
  fi
}

# Parse flags
while [[ $# -gt 0 ]]; do
  case $1 in
  --target-project)
    require_arg "$1" "${2:-}"
    TARGET_PROJECT="$2"
    shift 2
    ;;
  --bronze-bucket)
    require_arg "$1" "${2:-}"
    BRONZE_BUCKET="$2"
    shift 2
    ;;
  --silver-bucket)
    require_arg "$1" "${2:-}"
    SILVER_BUCKET="$2"
    shift 2
    ;;
  --metastore-id)
    require_arg "$1" "${2:-}"
    METASTORE_ID="$2"
    shift 2
    ;;
  --scripts-dir)
    require_arg "$1" "${2:-}"
    SCRIPTS_DIR="$2"
    shift 2
    ;;
  --service-account)
    require_arg "$1" "${2:-}"
    DATAPROC_SA="$2"
    shift 2
    ;;
  --subnet)
    require_arg "$1" "${2:-}"
    SUBNET="$2"
    shift 2
    ;;
  --region)
    require_arg "$1" "${2:-}"
    REGION="$2"
    shift 2
    ;;
  *)
    echo "Unknown argument: $1"
    exit 1
    ;;
  esac
done

# Ensure we have required values (either from TF or flags)
if [ -z "$TARGET_PROJECT" ] || [ -z "$BRONZE_BUCKET" ] || [ -z "$SILVER_BUCKET" ] || [ -z "$METASTORE_ID" ] || [ -z "$DATAPROC_SA" ] || [ -z "$SUBNET" ] || [ -z "$REGION" ]; then
  echo "Usage: $0 [--target-project <id>] [--bronze-bucket <name>] [--silver-bucket <name>] [--metastore-id <id>] [--scripts-dir <path>] [--service-account <email>] [--subnet <name>] [--region <region>]"
  exit 1
fi

# Validate values interpolated into comma-delimited Spark --properties
if [[ ! "$TARGET_PROJECT" =~ ^[a-z0-9][a-z0-9._-]+$ ]] || [[ ! "$SILVER_BUCKET" =~ ^[a-z0-9][a-z0-9._-]+$ ]]; then
  echo "Error: Invalid characters in target project or silver bucket name." >&2
  exit 1
fi

echo "Submitting Iceberg conversion job to Managed Spark Serverless..."
gcloud dataproc batches submit pyspark "$SCRIPTS_DIR/pyspark/05.03-iceberg_conversion.py" \
  --project="$TARGET_PROJECT" \
  --region="$REGION" \
  --deps-bucket="gs://$BRONZE_BUCKET" \
  --metastore-service="$METASTORE_ID" \
  --subnet="$SUBNET" \
  --service-account="$DATAPROC_SA" \
  --version=2.2 \
  --properties="\
spark.sql.defaultCatalog=lakehouse,\
spark.sql.catalog.lakehouse=org.apache.iceberg.spark.SparkCatalog,\
spark.sql.catalog.lakehouse.type=rest,\
spark.sql.catalog.lakehouse.uri=https://biglake.googleapis.com/iceberg/v1/restcatalog,\
spark.sql.catalog.lakehouse.warehouse=gs://$SILVER_BUCKET,\
spark.sql.catalog.lakehouse.rest.auth.type=org.apache.iceberg.gcp.auth.GoogleAuthManager,\
spark.sql.catalog.lakehouse.io-impl=org.apache.iceberg.hadoop.HadoopFileIO,\
spark.sql.catalog.lakehouse.header.x-goog-user-project=$TARGET_PROJECT,\
spark.sql.extensions=org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions,\
spark.sql.catalog.lakehouse.rest-metrics-reporting-enabled=false" \
  -- \
  "$BRONZE_BUCKET" \
  "$SILVER_BUCKET"

echo "Job submitted."
