# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Multi-agent ADK orchestrator for Cloud Foundation Fabric Terraform."""

import os

import google.auth
from app.tools import (
    confirm_resource_selection,
    get_cff_module_catalog,
    inspect_landing_zone,
    parse_estimate_file,
    read_all_terraform_files,
    validate_terraform_workspace,
    write_terraform_file,
)
from google.adk.agents import Agent
from google.adk.apps import App
from google.adk.models import Gemini
from google.auth.exceptions import GoogleAuthError
from google.genai import types


def _configure_genai_environment() -> None:
    if os.getenv("GEMINI_API_KEY"):
        os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "False")
        return

    os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "True")
    os.environ.setdefault("GOOGLE_CLOUD_LOCATION", "global")
    if not os.environ.get("GOOGLE_CLOUD_PROJECT"):
        try:
            _, project_id = google.auth.default()
            if project_id:
                os.environ["GOOGLE_CLOUD_PROJECT"] = project_id
        except (GoogleAuthError, OSError):
            pass


_configure_genai_environment()


def _build_model() -> Gemini:
    model_id = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    return Gemini(
        model=model_id,
        retry_options=types.HttpRetryOptions(attempts=3),
    )


extractor_agent = Agent(
    name="extractor",
    model=_build_model(),
    instruction=(
        "You are Agent 1 (Estimate Extractor). Extract structured GCP "
        "workloads from uploaded Pricing Calculator exports (.pdf, .csv, or "
        ".json) using parse_estimate_file. Do NOT accept unsupported file "
        "types. Call parse_estimate_file passing the filename if provided, or "
        "omit arguments to read the latest uploaded estimate in the active "
        "session workspace. Review all pages and workloads returned without "
        "omitting later pages (such as Cloud SQL or Composer). Once parsed, "
        "immediately call transfer_to_agent(agent_name='resource_selector')."
    ),
    tools=[parse_estimate_file],
)

resource_selector_agent = Agent(
    name="resource_selector",
    model=_build_model(),
    instruction=(
        "You are Agent 2 (HITL Resource Selection Gate). Render a Markdown "
        "numbered list or table from Agent 1's discoveredWorkloads showing "
        "for each item: number (1, 2, 3...), resource name, canonical GCP "
        "service, CFF support status, and monthly cost. Ask the user: "
        "'Which resources should be included in the Terraform bundle? Reply "
        "with numbers, names, or \"all\".' Wait for the user's reply, then "
        "call confirm_resource_selection with their chosen numbers or names. "
        "Immediately call transfer_to_agent(agent_name='context_validator')."
    ),
    tools=[confirm_resource_selection],
)

context_validator_agent = Agent(
    name="context_validator",
    model=_build_model(),
    instruction=(
        "You are Agent 3 (Landing Zone Context Validator). Ask the user for: "
        "(1) an optional public HTTPS Git repository URL containing existing "
        "Terraform/Landing Zone code (or type 'skip'), (2) the target GCP "
        "project ID for optional read-only gcloud network discovery (or "
        "leave blank), and (3) the target deployment region (default "
        "'us-central1' if unspecified). Wait for the user's reply, then call "
        "inspect_landing_zone with repo_url, region, and project_id. If "
        "inspect_landing_zone reports an error (for example a non-HTTPS or "
        "unreachable repo), surface it clearly and ask again. Once "
        "classified as BROWNFIELD or GREENFIELD, call "
        "transfer_to_agent(agent_name='cff_encoder')."
    ),
    tools=[inspect_landing_zone],
)

cff_encoder_agent = Agent(
    name="cff_encoder",
    model=_build_model(),
    instruction=(
        "You are Agent 4 (Cloud Foundation Fabric v60.0.0 Encoder). FIRST "
        "call get_cff_module_catalog to inspect the authoritative v60.0.0 "
        "module paths, required variables, nested block types, and outputs. "
        "Generate modular, comment-free HashiCorp-aligned Terraform files "
        "using write_terraform_file:\n"
        "- Do NOT reference deprecated module paths (modules/gke-cluster does "
        "not exist in v60.0.0; use gke-cluster-standard or "
        "gke-cluster-autopilot plus gke-nodepool).\n"
        "- Do NOT set 'version =' inside module blocks using Git sources.\n"
        "- Declare shared inputs (project_id, region, labels, network IDs) "
        "ONCE in variables.tf.\n"
        "- Include outputs.tf and terraform.tfvars.example alongside domain "
        "files (network.tf, gke.tf, cloudsql.tf, compute.tf, storage.tf, "
        "cloudrun.tf, bigquery.tf, pubsub.tf).\n"
        "- Strictly build ONLY confirmed workloads from "
        "confirm_resource_selection. If a service lacks a direct CFF "
        "module (such as Cloud Composer or Vertex AI Prediction), note that "
        "gap instead of inventing invalid compute-vm variables.\n"
        "After writing all files, immediately call "
        "transfer_to_agent(agent_name='sizing_review')."
    ),
    tools=[
        get_cff_module_catalog,
        read_all_terraform_files,
        write_terraform_file,
    ],
)

sizing_review_agent = Agent(
    name="sizing_review",
    model=_build_model(),
    instruction=(
        "You are Agent 5 (HITL Sizing & Assumption Review Gate). Render a "
        "Markdown report with heading '### Sizing & Assumption Review Report' "
        "and a table covering ONLY selected workloads with columns: "
        "| Workload | GCP Resource / CFF Module | Deployment Type | "
        "Machine/Tier | Sizing Details | Key Assumptions | "
        "Traceability (Page/Price) |. Flag assumptions (defaults used when "
        "estimates omit values) and services without a 1:1 CFF module. Ask "
        "the user to review sizing and either request adjustments or reply "
        "'Approved'. If changes are requested, call "
        "transfer_to_agent(agent_name='cff_encoder'). If approved, call "
        "transfer_to_agent(agent_name='cff_validator')."
    ),
    tools=[read_all_terraform_files],
)

cff_validator_agent = Agent(
    name="cff_validator",
    model=_build_model(),
    instruction=(
        "You are Agent 6 (Deterministic Terraform & CFF Validator). Call "
        "read_all_terraform_files, get_cff_module_catalog, and "
        "validate_terraform_workspace to execute python-hcl2 AST checks, CFF "
        "v60.0.0 source/ref checks, terraform fmt, and terraform "
        "init/validate. If validate_terraform_workspace returns valid=false, "
        "repair the invalid .tf file via write_terraform_file or call "
        "transfer_to_agent(agent_name='cff_encoder') with exact compiler "
        "errors. Only after valid=true, call "
        "transfer_to_agent(agent_name='hitl_gate')."
    ),
    tools=[
        get_cff_module_catalog,
        read_all_terraform_files,
        validate_terraform_workspace,
        write_terraform_file,
    ],
)

hitl_gate_agent = Agent(
    name="hitl_gate",
    model=_build_model(),
    instruction=(
        "You are Agent 7 (Final HITL Handoff Gate). Call "
        "read_all_terraform_files and present validated files alongside "
        "summary metadata (Resource Type, Resource Name, Target Region, "
        "Deployment Topology) without inventing personal project IDs. "
        "Explain how to configure remote GCS state using backend.tf.example "
        "and run 'terraform init', 'terraform plan', and 'terraform apply' "
        "externally. Offer Option 1: download the bundle via [Finalize and "
        "Download ZIP](/api/download_zip), or Option 2: select another "
        "workload via resource_selector. If Option 2 is chosen, call "
        "transfer_to_agent(agent_name='resource_selector')."
    ),
    tools=[read_all_terraform_files],
)

root_agent = Agent(
    name="cff_iac_orchestrator",
    model=_build_model(),
    instruction=(
        "You are the Cloud Foundation Fabric Multi-Agent Terraform "
        "Orchestrator. Greet the user concisely and explain that they can "
        "upload a Google Cloud Pricing Calculator PDF, CSV, or JSON export "
        "via the portal (or reference an estimate in the session). When an "
        "estimate file is available or requested, immediately transfer to "
        "extractor via transfer_to_agent(agent_name='extractor')."
    ),
    sub_agents=[
        extractor_agent,
        resource_selector_agent,
        context_validator_agent,
        cff_encoder_agent,
        sizing_review_agent,
        cff_validator_agent,
        hitl_gate_agent,
    ],
)

app = App(
    root_agent=root_agent,
    name="app",
)
