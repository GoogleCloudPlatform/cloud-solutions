# GenMedia Agentic Workflows

End-to-end marketing campaign agent built on **Google ADK**. Generates
personalized **text ads**, **image ads**, **asset sheets**, and **cinematic
video ads** (10s with voiceover + background music) for any product — then
publishes to **Google Ads** as a PMAX campaign.

## Quick Start

Run these commands from this directory (`lj_marketing_agent/`):

```bash
# 1. Create a virtual environment and install the locked dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements.txt

# 2. Configure the environment
cp .env.example .env

```

Open the `.env` file in a text editor and replace the placeholder values. Every
setting is described in [`.env.example`](.env.example).

```bash
# 3. Authenticate with Google Cloud (keyless Application Default Credentials)
gcloud auth application-default login
gcloud config set project <YOUR_PROJECT_ID>

# 4. Run the agent from the parent directory and select lj_marketing_agent
cd ..
adk web

```

Open `http://localhost:8000` in your browser.

## Prerequisites

### GCP Project Setup

Enable these APIs on your GCP project:

| API                 | Purpose                                     |
| :------------------ | :------------------------------------------ |
| Gemini platform API | Gemini and Gemini Omni models               |
| Cloud Storage       | Asset storage (images, videos)              |
| BigQuery            | Product catalog, inventory, sales analytics |
| Google Ads API      | PMAX campaign publishing                    |

### BigQuery Tables Required

The agent reads product and inventory data from BigQuery:

| Table                             | Purpose                                                    |
| :-------------------------------- | :--------------------------------------------------------- |
| `{BQ_DATASET}.products`           | Product catalog (sku, name, brand, price, image_uri, etc.) |
| `{BQ_DATASET}.inventory_analysis` | Stock levels, sales velocity, forecast data                |

### IAM Roles

Grant these roles to the identity that runs the agent (your user account for
local development, or the runtime service account when deployed). Grant each
role on the narrowest resource:

| Role                        | Grant on                        | Purpose                      |
| :-------------------------- | :------------------------------ | :--------------------------- |
| `roles/aiplatform.user`     | Project                         | Gemini platform model access |
| `roles/storage.objectUser`  | Artifacts and datastore buckets | Read and write assets        |
| `roles/bigquery.jobUser`    | Project                         | Run BigQuery query jobs      |
| `roles/bigquery.dataViewer` | `{BQ_DATASET}` dataset          | Read products and inventory  |

Setup-only roles (for the person who registers the agent in Gemini Agent) are
listed in [Integrate with Gemini Agent](#integrate-with-gemini-agent). Don't
grant them to the runtime identity.

### System Dependencies

| Dependency   | Purpose                                 | Install                       |
| :----------- | :-------------------------------------- | :---------------------------- |
| Python 3.13+ | Runtime                                 | Required                      |
| ffmpeg       | Logo and end-card overlays on video ads | `brew install ffmpeg` (macOS) |
| ffprobe      | Video duration detection                | Included with ffmpeg          |

### Model Access

| Model                    | Status              |
| :----------------------- | :------------------ |
| `gemini-4-neon`          | Generally available |
| `gemini-3-pro-image`     | Generally available |
| `gemini-3.1-flash-image` | Generally available |
| `gemini-omni-1.2-flash`  | Generally available |

`gemini-omni-1.2-flash` generates the voiceover and background music together
with the video, so no separate text-to-speech or music model is needed.

### Model and Location Settings

Set these values in your `.env` file so that the agent uses the models listed
above:

| Variable                             | Value                                            |
| :----------------------------------- | :----------------------------------------------- |
| `GOOGLE_CLOUD_LOCATION`              | `global`                                         |
| `IMAGE_GENERATION_MODEL`             | `gemini-3-pro-image` or `gemini-3.1-flash-image` |
| `LLM_GEMINI_MODEL_MARKETING_ANALYST` | `gemini-4-neon`                                  |

`gemini-omni-1.2-flash` is available only in the `global` location, and
`gemini-4-neon` is available in the `global`, `us`, and `eu` locations. The root
agent, the trend agent, product extraction, and video generation read
`GOOGLE_CLOUD_LOCATION`, so keep it set to `global`. Campaign generation, trend
research, product research, text ads, and image generation always use the
`global` location.

`gemini-4-neon` uses fixed sampling values, so the agent doesn't set
`temperature` or `top_p` for its calls. Short responses, such as text ads, use
the `LOW` thinking level so that thinking tokens don't use up the output token
limit. The agent uses the models' default safety filters.

### Data Handling

- **Web grounding:** Campaign generation, trend research, and product research
  use Grounding with Google Search. Google stores the search queries and the
  context sent with them for up to 3 days, and this storage can't be disabled.
  Campaign generation can include text from reference documents that you upload.
  To keep that content out of grounding logs, set
  `SEARCH_GROUNDING_TOOL=enterprise_web_search` in `.env` to use Web Grounding
  for Enterprise, which doesn't log customer data.
- **Context caching:** Gemini models cache repeated prompt prefixes implicitly
  to reduce cost and latency. See
  [Context caching](https://docs.cloud.google.com/gemini/platform/models/capabilities/context-caching)
  for how long cached content is kept.
- **URL fetching:** The agent only fetches HTTPS URLs that resolve to public IP
  addresses, and it checks every redirect. Private, loopback, link-local, and
  metadata server addresses are blocked.

## Project Structure

```text
lj_marketing_agent/                 # Project root (deploy this folder)
├── __init__.py                     # Re-exports root_agent
├── agent.py                        # Re-exports root_agent
├── .env.example                    # Template for the required .env file
├── requirements.in                 # Direct dependencies
├── requirements.txt                # Locked, hashed dependencies
├── adk_common/                     # Shared utilities (GCS, logging, Gemini, URL safety)
└── lj_marketing_agent/             # Agent source code
    ├── agent.py                    # root_agent, tools, and video pipeline
    ├── prompt.md                   # Agent instruction template
    ├── config.py                   # BigQuery and model defaults
    ├── schema.py                   # Pydantic models (Product, Brand, etc.)
    ├── campaign_utils.py           # Campaign XML parser
    ├── generate_campaigns.py       # Gemini → campaign XML
    ├── generate_display_ad.py      # On-request ad editing
    ├── data/
    │   └── products.py             # Product database (BigQuery)
    ├── sub_agents/
    │   └── trend_spotter.py        # Market trend research (Google Search)
    ├── tools/
    │   ├── inventory.py            # BigQuery inventory queries
    │   └── sales.py                # BigQuery sales queries
    ├── skills/                     # 6 ADK Skills (progressive disclosure)
    │   ├── ad-copywriting/
    │   ├── video-storytelling/
    │   ├── visual-direction/
    │   ├── brand-strategy/
    │   ├── trend-analysis/
    │   └── platform-specs/
    └── prompts/
        └── trend_spotter.md

```

### Dependencies

- `adk_common/` — Shared utilities (GCS, logging, artifact rendering, URL safety
  checks).
- `ads_agent/` — Google Ads PMAX publisher. Optional — the agent works without
  it.

## Agent Flow

```text
Product Selection → Trend Research → Campaign Setup → Personalization
→ Asset Sheets → Text Ads (RSA) → Image Ads → Video Ads (10s cinematic)
→ Publish to Google Ads (PMAX)

```

Each asset type includes user approval — the user can request regeneration of
specific assets before proceeding.

### Three Entry Paths

**Product URL:** Paste a product page URL. The agent extracts the product
details and images automatically.

**Inventory-Based:** Query BigQuery for high-stock/low-velocity products, select
one, and auto-fill all details.

**Manual Setup:** Provide the product name, brand, description, price, image,
logo, and reference documents.

### Personalization

5 customer personas tailor all generated ads:

1.  Family with Kids
1.  Vacation/Travel Enthusiast
1.  Young Professional
1.  Fitness/Wellness Seeker
1.  Luxury/Premium Lifestyle

### Video Pipeline (Single-Shot Gemini Omni)

```text
Single-Shot Video Generation [gemini-omni-1.2-flash] ── 10s
├── Includes built-in voiceover narration (20-25 words)
├── Includes built-in background music
└── Produces 10-second 16:9 commercial video ad
Post-production [ffmpeg] ─────────────────────────── Logo and end-card overlays

```

Post-production adds the brand logo and an end-card overlay (brand, tagline,
price) to the last 3 seconds of the video.

### Models Used

| Component             | Model                                           |
| :-------------------- | :---------------------------------------------- |
| Root Agent            | `gemini-4-neon`                                 |
| Campaign Generation   | `gemini-4-neon` + web grounding                 |
| Trend Research        | `gemini-4-neon` + Google Search                 |
| Image Ads + Keyframes | `IMAGE_GENERATION_MODEL` (Gemini Image)         |
| Video Ads             | `gemini-omni-1.2-flash` (Single-shot 10s video) |
| Voiceover and Music   | Built-in via Gemini Omni                        |
| Text Ads              | `gemini-4-neon` (JSON output)                   |

## Authentication

The agent uses keyless authentication. Don't create or download service account
keys.

### Development (local)

```bash
gcloud auth application-default login

```

### Production (deployed)

Deployed agents use the identity of the platform: the Agent Runtime agent
identity or service account, or the Cloud Run service account. Grant that
identity the roles in [IAM Roles](#iam-roles).

### Service Account Impersonation

```bash
gcloud auth application-default login \
  --impersonate-service-account=<sa-name>@<project>.iam.gserviceaccount.com

```

## Deployment

### Agent Runtime (Gemini platform) — Recommended

Deploy the agent to Agent Runtime on the Gemini platform for production use.

#### Deployment Prerequisites

- GCP project with the Gemini platform API enabled
- `gcloud` CLI authenticated with sufficient permissions
- ADK CLI from `requirements.txt` (`google-adk`), which includes
  `adk deploy agent_engine`

#### Important: Import Requirements

All imports across the codebase **must use relative imports** — Agent Runtime
renames the package directory at deploy time, breaking absolute imports:

- Within `lj_marketing_agent/`: use `from ..adk_common.utils.xxx import yyy`
- Within `lj_marketing_agent/sub_agents/`: use
  `from ...adk_common.utils.xxx import yyy`
- Within `adk_common/utils/`: use `from .xxx import yyy`
- Within `lj_marketing_agent/` for sibling modules: use
  `from ..config import xxx`, `from ..schema import xxx`

#### Deploy Steps

```bash
# 1. Make sure lj_marketing_agent/.env exists (see Quick Start)

# 2. From the parent directory, deploy to Agent Runtime
cd ..
adk deploy agent_engine \
  --project=<YOUR_PROJECT_ID> \
  --region=us-central1 \
  --display_name="genmedia-agentic-workflows" \
  lj_marketing_agent

```

On success you'll see the deployed agent in Cloud Console > Agent Runtime.

#### Troubleshooting

If deploy fails with `failed to start and cannot serve traffic`, check the logs:

```bash
gcloud logging read \
  'resource.type="aiplatform.googleapis.com/ReasoningEngine" AND severity>=ERROR' \
  --project=<YOUR_PROJECT_ID> \
  --limit=5 \
  --format="value(textPayload)"

```

Common issues:

- **`ModuleNotFoundError: No module named 'xxx'`** — An absolute import exists.
  Change to relative import.
- **`Invalid requirement: '/app/agents/...'`** — A Docker-style path in
  `requirements.txt`. Remove it.
- **Missing environment variable at startup** — Compare `.env` with
  `.env.example`; every setting without "(optional)" is required.

### Integrate with Gemini Agent

Once deployed to Agent Runtime, register the agent in Gemini Agent.

#### Step 1: Enable APIs

```bash
gcloud services enable discoveryengine.googleapis.com --project=<PROJECT_ID>

```

#### Step 2: IAM Roles

Grant these setup roles to the person registering the agent (not to the runtime
identity):

| Role                                      | Purpose                             |
| :---------------------------------------- | :---------------------------------- |
| `roles/discoveryengine.agentspaceAdmin`   | Manage Gemini Agent apps and agents |
| `roles/aiplatform.viewer`                 | View Agent Runtime deployments      |
| `roles/serviceusage.serviceUsageConsumer` | API quota/billing                   |

#### Step 3: Create or Use a Gemini Agent App

If you already have a Gemini Agent app, skip to Step 4. Otherwise:

1.  In the Google Cloud console, go to the **Gemini Agent** page
1.  Click **Create app**
1.  Set the app name and click **Create**

#### Step 4: Register the Agent

1.  On the **Gemini Agent** page, click your app, and then click **Agents**
1.  Click **Add agent** > **Custom agent via Agent Runtime**
1.  Set **Agent name** to `GenMedia Agentic Workflows`
1.  Set the Agent Runtime resource path:
    `projects/<PROJECT_ID>/locations/us-central1/reasoningEngines/<ENGINE_ID>`
1.  Skip Authorization (can add later)
1.  Click **Create**

You can also register the agent with the
[Agents CLI](https://google.github.io/agents-cli).

#### Step 5: Add User Permissions

1.  In the Gemini Agent app > **Agents** > click on your agent
1.  Go to **User permissions** > **Add user**
1.  Add the user's email with **Agent User** role

#### Step 6: Set Up Identity Provider

1.  In the Gemini Agent app, go to **Integration**
1.  Select **Use Google Identity**
1.  Note the webapp URL provided

#### Step 7: Verify

List the agents deployed to Agent Runtime with the REST API:

```bash
curl -H "Authorization: Bearer $(gcloud auth print-access-token)" \
  "https://us-central1-aiplatform.googleapis.com/v1/projects/<PROJECT_ID>/locations/us-central1/reasoningEngines"

```

Access the agent via:

- **Gemini Agent web app URL** from Step 6
- **`@genmedia-agentic-workflows`** mention in the Gemini Agent chat box
- **Agents sidebar** (if pinned by admin)

### Cloud Run (Alternative)

`adk deploy cloud_run` builds the container image with Cloud Build, stores it in
Artifact Registry, and deploys it. The arguments after `--` keep the service
private behind Identity-Aware Proxy (IAP):

```bash
cd ..
adk deploy cloud_run \
  --project=<PROJECT_ID> \
  --region=us-central1 \
  --service_name=genmedia-agentic-workflows \
  --with_ui \
  lj_marketing_agent \
  -- \
  --no-allow-unauthenticated \
  --iap \
  --service-account=<runtime-sa>@<PROJECT_ID>.iam.gserviceaccount.com \
  --memory=4Gi \
  --cpu=2 \
  --timeout=900 \
  --concurrency=1

# Allow IAP to invoke the service
gcloud run services add-iam-policy-binding genmedia-agentic-workflows \
  --region=us-central1 \
  --member=serviceAccount:service-<PROJECT_NUMBER>@gcp-sa-iap.iam.gserviceaccount.com \
  --role=roles/run.invoker

# Grant a user access through IAP
gcloud iap web add-iam-policy-binding \
  --member=user:<USER_EMAIL> \
  --role=roles/iap.httpsResourceAccessor \
  --region=us-central1 \
  --resource-type=cloud-run \
  --service=genmedia-agentic-workflows

```

## Verification

1.  Open agent UI
1.  Say "show me inventory opportunities"
1.  Select a product — verify product image displays inline
1.  Proceed: trends → campaigns → personalize → asset sheets → text ad → image
    ads → video ad
1.  Check: realistic images, 10s video, voiceover + music full duration, logo
    and end-card overlays
1.  Publish to Google Ads (optional)
