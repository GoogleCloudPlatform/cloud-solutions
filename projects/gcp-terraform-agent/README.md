# GCP Terraform Agent

Multi-agent Google Cloud Architecture and Cloud Foundation Fabric (`v60.0.0`)
Terraform generator powered by **Google ADK**, **Gemini**, **FastAPI**, and
**Cloud Run**.

## Overview

`gcp-terraform-agent` bridges Google Cloud Pricing Calculator exports (`.pdf`,
`.csv`, `.json`) and Cloud Foundation Fabric infrastructure modules with
deterministic validation:

1.  **Full Estimate Ingestion (`extractor`):** Extracts every page of Pricing
    Calculator PDF, CSV, or JSON exports without truncation, skips category
    subtotals accurately, and preserves cost and sizing attributes in
    per-session ADK state.
1.  **Human-in-the-Loop Resource Selection (`resource_selector`):** Presents
    discovered workloads and monthly estimates so operators select which
    services to scaffold.
1.  **Brownfield & Greenfield Landing Zone Discovery (`context_validator`):**
    Validates public HTTPS Git repositories via `python-hcl2` AST parsing and
    supports scoped read-only `gcloud compute networks list --project ...`
    discovery.
1.  **Grounded CFF `v60.0.0` Encoding (`cff_encoder`):** Queries verified
    `v60.0.0` Cloud Foundation Fabric module schemas (`net-vpc`,
    `net-vpc-firewall`, `gke-cluster-standard`, `gke-cluster-autopilot`,
    `gke-nodepool`, `cloudsql-instance`, `compute-vm`, `gcs`, `cloud-run-v2`,
    `bigquery-dataset`, `pubsub`) and generates HashiCorp-structured files
    (`versions.tf`, `providers.tf`, `variables.tf`, `backend.tf.example`, and
    modular `.tf` files).
1.  **Sizing & Assumption Review Gate (`sizing_review`):** Displays a Markdown
    traceability table mapping every generated resource to its source PDF or CSV
    page, SKU assumptions, and any services lacking a direct 1:1 CFF module.
1.  **Deterministic Compiler Validation (`cff_validator`):** Runs `python-hcl2`
    AST checks, duplicate-variable validation, CFF `v60.0.0` source validation,
    `terraform fmt`, and `terraform init -backend=false` + `terraform validate`
    before releasing output.
1.  **Session-Isolated Handoff (`hitl_gate`):** Serves per-session downloads at
    `/api/download_zip?session_id=...` with explicit external GCS backend
    instructions rather than executing unattended `terraform apply`.

## Architecture

```text
Pricing Calculator (.pdf/.csv/.json)
   │
   ▼
[extractor] ──▶ [resource_selector] ──▶ [context_validator]
                                              │  (HTTPS Git HCL AST / scoped gcloud)
                                              ▼
[hitl_gate] ◀── [cff_validator] ◀── [sizing_review] ◀── [cff_encoder (CFF v60.0.0)]
                     │
                     └── terraform fmt + python-hcl2 + terraform validate
```

## Quick Start

### Prerequisites

- Python 3.11+ and `uv`
- `git` and `terraform` (`>= 1.5.0`)
- Google Cloud credentials (`gcloud auth application-default login` or
  `GEMINI_API_KEY`)

### Local Portal

```bash
uv sync --all-groups --extra lint
export GOOGLE_CLOUD_PROJECT="your-gcp-project-id"
export GEMINI_MODEL="gemini-2.5-flash"
uv run uvicorn app.fast_api_app:app --host 0.0.0.0 --port 8080
```

Open `http://localhost:8080/portal` in your browser.

### Container & Cloud Run Deployment

1.  Build and push the container image (`git` and `terraform` are bundled in the
    image; live `gcloud` network lookup requires local workstation credentials
    or a `gcloud` binary):

    ```bash
    gcloud builds submit --tag us-central1-docker.pkg.dev/YOUR_GCP_PROJECT_ID/gcp-terraform-agent/app:latest
    ```

1.  Configure Terraform variables from
    `deployment/terraform/single-project/vars/env.tfvars.example` and deploy
    (configured with `max_instance_count = 1` while session workspaces are
    stored on local container disk; wire `SESSION_SERVICE_URI` and GCS artifact
    storage before scaling beyond 1 instance):

    ```bash
    cd deployment/terraform/single-project
    terraform init
    terraform plan -var-file=vars/env.tfvars
    terraform apply -var-file=vars/env.tfvars
    ```

### Optional Portal Bearer Protection

Set `PORTAL_API_TOKEN` in the runtime environment to require
`Authorization: Bearer <token>` on `/api/*` endpoints.

## Running Tests and Linters

```bash
uv run ruff check app tests
uv run ty check
uv run pytest tests/unit -v
```
