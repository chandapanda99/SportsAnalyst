# Local environment settings

Copy `.env.example` to `.env` for development and set your model-provider values.
The application reads `.env` and process environment variables; process values take
precedence. Never commit a populated env file or put credentials in frontend/Vite
variables. Hosting deployment files are intentionally not part of the current setup.

## What you need

The libraries for open soccer events and SPADL/xT are part of the standard
installation, so no extra is needed. They read event data; they are not a hosted
service or model API. The packaging smoke check loads the bundled xT model. Source
availability and data-use terms still apply independently of library installation.

- **Azure Foundry:** `MODEL_PROVIDER=azure_foundry`, `MODEL`, `FOUNDRY_ENDPOINT`,
  and `FOUNDRY_API_KEY` (or an explicitly configured supported identity).
  Model calls can still incur provider charges.
- **Message formatting:** optionally set `CHAT_MODEL` for summaries and follow-up
  wording only. Omit it to reuse `MODEL`. `REASONING_EFFORT` controls analysis
  reasoning; `CHAT_REASONING_EFFORT` independently controls the Azure Foundry
  wording model when `CHAT_MODEL` is set. Omit it or leave it blank to use that
  model's default. `PLANNER_REASONING_EFFORT` raises or lowers effort for the
  research planner alone. If the wording model rejects its reasoning option, the
  app retries that call once without it. Use an effort supported by the selected deployment; Ollama
  does not currently apply these reasoning settings.
- **Ollama instead:** set `MODEL_PROVIDER=ollama`, `OLLAMA_BASE_URL` and
  `OLLAMA_MODEL`. Foundry credentials are unnecessary for that provider.
- **Soccer enrichment:** `SOCCER_UNDERSTAT_ENABLED=true` enables optional Understat
  team-match xG, native player-match statistics and shot locations through the
  locked SoccerData parser for the five configured European domestic leagues.
  Source availability is verified during acquisition. xG models stay separate;
  ESPN player comparisons require a verified identity mapping. Understat downloads
  run in workers with bounded HTTP transport; no browser is launched. Disable the
  flag to keep existing data readable while preventing new Understat acquisition.
- **WhoScored event recaps:** enabled by default; select
  `whoscored_events` in the soccer Data library for a configured European domestic
  league. The worker uses bounded, cached HTTP acquisition with SoccerData's
  parser, without launching Chrome. Source blocks (including HTTP 403) are
  reported as unavailable enrichment; static event cards and commentary zones
  continue to work. Coverage is not guaranteed. Only uniquely corroborated
  events enrich the selected ESPN timeline event; source streams remain separate.
  Set `SOCCER_WHOSCORED_ENABLED=false` only to disable new acquisition.
- **Data location:** omit `DATA_DIR` for the standard per-user folder, or choose a
  path deliberately. Changing it does not migrate datasets or investigation history.
- **Performance:** `DATASET_CACHE_MB` and `DATASET_SYNC_CONCURRENCY` control cache
  and bounded downloads. Start with the template values and tune when necessary.
- **Diagnostics:** `LOG_LEVEL` controls logging. `LANGSMITH_*` configures optional
  tracing; tracing is not required.

## Local server versus Windows desktop

The standalone development server uses `PERSISTENCE_BACKEND=local`,
`JOB_BACKEND=local` and `JOB_PROGRESS_TRANSPORT=stream`. No separate worker or
external database is needed.

The Windows launcher configures `JOB_BACKEND=sqlite` and manages its sibling worker
automatically. Do not manually select SQLite for a standalone server without
starting `sports-analyst-worker`, or its jobs will remain queued.

SQL row limits, history limits, checksums, event timeouts, job admission and
worker polling/lease/heartbeat/retry settings already have defaults in
`src/sports_analyst/config.py`. Existing intentional private overrides are retained.
`MAX_ACTIVE_JOBS` limits queued/running work, not worker concurrency.

`SPORTS_ANALYST_DATA_ADMIN_TOKEN` is an optional deletion-protection setting.
It is not required for a trusted local installation and is not general authentication.
Do not expose an unauthenticated development server to the public internet.

## Windows signing

`WINDOWS_SIGNING_*` belongs to installer builds, not analysis or dataset syncing.
The PowerShell scripts read process environment variables, not `.env`. Export
signing values to the build process and never distribute private signing material.
See the [desktop build guide](desktop.md#build-the-installer).

## Provider examples

The application supports Azure Foundry and Ollama. Provider settings remain in the backend and are never sent to the browser or analysis tools.

### Azure Foundry

Azure Foundry is the default provider and uses the OpenAI-compatible `/openai/v1/` endpoint with the Responses API.

```dotenv
MODEL_PROVIDER=azure_foundry
MODEL=gpt-5.6-luna
FOUNDRY_ENDPOINT=https://YOUR-RESOURCE.openai.azure.com/openai/v1/
FOUNDRY_API_KEY=
REASONING_EFFORT=medium
```

If `FOUNDRY_API_KEY` is empty, authentication uses `DefaultAzureCredential`. For local development, sign in with a supported Azure developer credential such as Azure CLI
before starting the API.

### Ollama

```dotenv
MODEL_PROVIDER=ollama
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen3:32b
```

The selected Ollama model must support the structured output and tool-calling behavior needed by the agent workflow.

Check the active configuration with:

```powershell
uv run sports-analyst providers check
```

If provider construction or model synthesis fails, the completed deterministic evidence remains available and the saved report is marked as a fallback.

### Changing the model while the app runs

Select the AI model indicator at the bottom of the side navigation to view and change
the provider, endpoint, deployments, reasoning effort and sign-in. **Test & save**
makes one short request to each distinct model in use (analysis, wording and any
per-role models) before applying anything. If the check fails, the previous connection stays in use and the
dialog shows why. Reports already running finish with the model they started with;
new reports use the new settings.

**Per-role models and limits** in the same dialog gives the research planner, report
writer and claim reviewer their own models; blank fields use the analysis model.
With Azure Foundry each role can also have its own reasoning effort, and the request
timeout (10 to 1,800 seconds) and retries (0 to 10) are set here. With Ollama the
section sets the per-role models and the context window (4,096 to 262,144 tokens).
The matching variables are in the [settings reference](#settings-reference).

The API key is write-only: the app reports only whether one is saved and never
returns or logs it. A saved key is not reused when the endpoint moves to a different
server; enter the key for the new endpoint or choose Microsoft Entra sign-in.
Choosing Ollama clears `CHAT_MODEL`, because that names an Azure deployment.

Where changes are kept:

- **Windows desktop:** saved for the next launch. Non-secret values go to
  `desktop.json` in the per-user config folder and the key goes to Windows
  Credential Manager, the same places as first-run setup. The background worker
  picks up the change before its next job. Variables already set in the shell
  environment still win at startup.
- **Development server (`sports-analyst serve`):** applies until the server
  restarts. `.env` is never rewritten; copy the values there to keep them.
- **Hosted deployments** (`JOB_BACKEND=object`), API-only replicas, and a SQLite
  queue with a separately started worker show the settings read-only, because the
  process that runs analyses would not see the change.

### LangSmith tracing

LangSmith tracing is opt-in. Add the following to `.env` to trace the deterministic pipeline and Deep Agent activity:

```dotenv
LANGSMITH_TRACING=true
LANGSMITH_ENDPOINT=https://api.smith.langchain.com
LANGSMITH_API_KEY=
LANGSMITH_PROJECT=open-sports-analyst-local
# LANGSMITH_WORKSPACE_ID=
```

Each investigation is a root trace with child spans for planning, data loading, deterministic analysis, synthesis, and persistence. Follow-ups use the original investigation
ID as their `thread_id`, while retaining their own `investigation_id`. Trace metadata contains scope identifiers and counts, not raw datasets or credentials. Tracing is
fail-open: configuration or delivery failures are logged but do not fail an investigation.

## Settings reference

All settings use the following environment variables and may be placed in `.env`.

|                         Variable                         |              Default              | Purpose                                                                                                      |
|:--------------------------------------------------------:|:---------------------------------:|--------------------------------------------------------------------------------------------------------------|
|                        `DATA_DIR`                        |   Platform user-data directory    | Local catalog, Parquet, and investigation root                                                               |
|                     `MODEL_PROVIDER`                     |          `azure_foundry`          | Active provider: `azure_foundry` or `ollama`                                                                 |
|                         `MODEL`                          |          `gpt-5.6-luna`           | Azure Foundry model/deployment name                                                                          |
|                       `CHAT_MODEL`                       |               Empty               | Optional summary/follow-up wording model; falls back to `MODEL`                                              |
|                 `CHAT_REASONING_EFFORT`                  |               Empty               | Azure wording model reasoning; blank uses its default, independently of analysis                             |
|                    `FOUNDRY_ENDPOINT`                    |               Empty               | HTTPS endpoint ending in `/openai/v1/`                                                                       |
|                    `FOUNDRY_API_KEY`                     |               Empty               | Optional API key; empty uses `DefaultAzureCredential`                                                        |
|                    `REASONING_EFFORT`                    |             `medium`              | Provider reasoning setting                                                                                   |
|                `PLANNER_REASONING_EFFORT`                |               Empty               | Research planner reasoning only; blank uses `REASONING_EFFORT`                                               |
|   `PLANNER_MODEL` / `SYNTHESIS_MODEL` / `REVIEW_MODEL`   |               Empty               | Deployment for the research planner, report writer or claim reviewer; blank uses `MODEL` (or `OLLAMA_MODEL`) |
| `SYNTHESIS_REASONING_EFFORT` / `REVIEW_REASONING_EFFORT` |               Empty               | Report-writer and claim-reviewer reasoning; blank uses `REASONING_EFFORT`                                    |
|                 `MODEL_TIMEOUT_SECONDS`                  |               `300`               | Azure Foundry per-request timeout                                                                            |
|                   `MODEL_MAX_RETRIES`                    |                `3`                | Azure Foundry retries for rate-limit and transient server errors                                             |
|                    `OLLAMA_BASE_URL`                     |     `http://127.0.0.1:11434`      | Ollama server                                                                                                |
|                      `OLLAMA_MODEL`                      |            `qwen3:32b`            | Ollama model                                                                                                 |
|                     `OLLAMA_NUM_CTX`                     |              `32768`              | Ollama context window (4096–262144); the Ollama default truncates the instructions                           |
|                     `SQL_ROW_LIMIT`                      |              `10000`              | Maximum constrained-SQL result rows                                                                          |
|              `EVENT_STREAM_TIMEOUT_SECONDS`              |               `120`               | SSE inactivity timeout before frontend recovery                                                              |
|                `DATASET_SYNC_CONCURRENCY`                |                `2`                | Parallel downloads per process (1–8); see [download performance](data-downloads.md#download-performance)     |
|                    `DATASET_CACHE_MB`                    |               `384`               | Shared in-memory snapshot cache across initialized sports per runtime; `0` disables it                       |
|            `VERIFY_DATASET_CHECKSUMS_ON_LOAD`            |              `false`              | Recalculate SHA-256 whenever a manifest is loaded                                                            |
|              `INVESTIGATION_HISTORY_LIMIT`               |               `50`                | Default compact history page size                                                                            |
|                       `LOG_LEVEL`                        |              `INFO`               | Backend logging level                                                                                        |
|                   `LANGSMITH_TRACING`                    |              `false`              | Enable LangSmith tracing                                                                                     |
|                   `LANGSMITH_ENDPOINT`                   | `https://api.smith.langchain.com` | LangSmith API endpoint                                                                                       |
|                   `LANGSMITH_API_KEY`                    |               Empty               | LangSmith API key                                                                                            |
|                   `LANGSMITH_PROJECT`                    |    `open-sports-analyst-local`    | Destination LangSmith project                                                                                |
|                 `LANGSMITH_WORKSPACE_ID`                 |               Empty               | Optional workspace for scoped API keys                                                                       |

Set `LOG_LEVEL=DEBUG` for lightweight diagnostics. Logs include IDs, lifecycle stages, timings, result counts, model/fallback outcomes, citation repair, and event timeouts.
They intentionally exclude prompts, questions, evidence contents, SQL text, managed paths, credentials, and raw model responses.

## Mobile development testing

The web workbench reflows for narrow screens. NFL/college-football fields and NBA courts offer an expanded view with zoom buttons, touch pan/pinch, a play-focus shortcut, and
a full-view reset. Tap a marker or use the player/event picker for persistent details; recorded, projected, and inferred labels are preserved. Escape closes the expanded view
and restores focus.

On phones, mixed-metric comparisons show exact values and first-to-last numeric differences before the optional chart. Rate differences use percentage points, not relative
percentage changes. Metric filters and expanded charts remain available. College-football comparison tables and the report's key-metrics stat sheet scroll inside their own
labeled regions. The report bar is one row that scrolls sideways, and the follow-up box stays pinned to the bottom of the screen on a single row.

For mobile QA, check 320px and 390px portrait layouts, landscape, the on-screen keyboard, marker selection, expand/zoom/reset, report navigation through the report bar, and
the pinned follow-up box with the keyboard open. Desktop browser emulation is useful but does not replace Android Chrome and iPhone Safari checks, especially for pinch
gestures, safe areas, and keyboard behavior.

### Testing over cellular with ngrok

Use `ngrok.yml.example` as the template for a private `ngrok.local.yml` (the local file is excluded from Git and Docker build contexts). Replace the authtoken with your ngrok
dashboard authtoken and replace the entire password placeholder with a long, unique password. The browser username is `mobile`. Do not put model-provider credentials in this
file. If you need a particular endpoint URL, uncomment `url` and use the exact HTTPS dev domain assigned in your ngrok dashboard.

From the repository root, build the frontend and start the API:

```cmd
npm --prefix frontend run build
uv run sports-analyst serve
```

Confirm `http://127.0.0.1:8767` opens the built app, then in a separate terminal:

```cmd
ngrok config check --config .\ngrok.local.yml
ngrok start sports-analyst --config .\ngrok.local.yml
```

Open the HTTPS forwarding address on your phone over cellular and authenticate as `mobile` with your chosen password. Both the frontend and `/api` use this single protected
endpoint; Vite is not needed. Keep the API and tunnel running while testing; Ctrl+C stops the tunnel. Anyone with the browser credentials has access to the local app's data
and operations, including model-backed requests, so do not share them. ngrok transports your requests through its service; use test data where possible. Do not commit the
local configuration or copy it into deployment/installer artifacts.
