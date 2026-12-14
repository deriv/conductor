# Conductor

> AI agent orchestration platform for low-code tools — GoRules, BuildShip, Supabase, Datadog, incident.io, and more.

Conductor is an open-source, multi-agent AI platform for business rules, pull-request review, specs turned into code, incident investigation, and bug filing. The same specialists are available through two interfaces:

- **[ADK web](https://github.com/google/adk-python)** — a local UI. Pick an agent and chat. [Setup](#5-set-up-adk-web).
- **Slack** — mention `@Conductor`. The engineer manager routes the request. [Setup](#6-set-up-slack).

Built on [Google ADK](https://github.com/google/adk-python) with specialized agents for each domain.

---

## Agents

Specialists the engineer manager can route to (source of truth: `AGENT_REGISTRY` in [`src/config/agent_registry.py`](src/config/agent_registry.py)). In ADK web, open `slack_orchestrator` for that routing, or open a specialist package directly. In Slack, `@Conductor` always goes through the engineer manager. The engineer manager only routes to specialists whose services are configured; the others are hidden and it tells you what they need (see [docs/DEVELOPER_GUIDE.md](docs/DEVELOPER_GUIDE.md#integrations-you-configure-not-ones-that-ship-data)).

| Agent | Description |
|-------|-------------|
| **Business Rules Engineer (Write Access)** | Design, implement, and optimise [GoRules](https://gorules.io) decision models |
| **Business Rules Analyst (Read-Only)** | Read-only analysis and explanation of existing GoRules business logic |
| **API Builder Analyst (Read-Only)** | Read-only analysis of BuildShip API workflows |
| **Code Reviewer** | PR reviews covering quality, security, and architecture |
| **Security Reviewer** | Security reviews, vulnerability scanning, and authorized pentesting |
| **API Builder Engineer (BuildShip)** | Build and optimise [BuildShip](https://buildship.com) workflows via GitHub |
| **Web Quality Automation Engineer** | Playwright, PostHog analytics, TestMu, native mobile, web performance |
| **Release Automation Engineer** | Triggers GitHub Actions workflows and reports results in Slack |
| **System Analysis Engineer** | Incident investigation and health analysis via Datadog + incident.io |
| **Issue-to-PR Engineer** | Converts GitHub issues / ClickUp tasks into pull requests |
| **OpenSpec Planner** | Plans OpenSpec changes and opens the feature PR |
| **Spec-based Coder** | Implements OpenSpec changes, verifies with tests, syncs and archives |
| **Modify-PR Engineer** | Pushes follow-up changes onto an existing pull request |
| **QA Manager** | Dumps a bughunt Slack channel, files bugs, comments on GitHub issues |
| **GitHub Project Board Assistant** | Manages GitHub Project boards and pull requests |
| **API Reference Analyst** | API details on demand: request/response examples, auth, required scopes (OpenAPI catalog) |

The **Engineer Manager** (`slack_orchestrator`) routes each Slack request to the right specialist. Slack workspace research (channels, users, history) is an orchestrator *tool* backed by `slack_research_agent`, not a routable specialist.

---

## Architecture

```
ADK web (local UI)
  │
  ▼
specialist packages (each */agent.py exposes root_agent)

Slack
  │
  ▼
slack-bot → adk-server (FastAPI + Google ADK) → Engineer Manager → the same specialists

Shared by both
  ├── code-executor     (sandboxed shell, git/gh with GitHub App tokens)
  ├── openclaw-browser  (Playwright browser)
  ├── LiteLLM proxy     (all model calls, OpenAI-compatible)
  └── Supabase          (optional: sessions/memory, knowledge bases, embeddings)
```

**Key design patterns:**
- **Agent Registry** (`src/config/agent_registry.py`) — single source of truth for agent metadata; drives the Slack App Home roster, orchestrator routing prompt, and classifier
- **Proactive Classification** — optionally watches configured Slack channels and routes relevant messages automatically
- **GitHub App** — git/gh operations use short-lived per-org installation tokens (no static PATs)
- **Supabase** — conversation history, memory, knowledge bases, and semantic search (pgvector)

---

## Prerequisites

- **Python 3.13** (see [`.python-version`](.python-version); `pyproject.toml` allows ≥3.12) and **[uv](https://github.com/astral-sh/uv)**
- An **OpenAI-compatible [LiteLLM proxy](https://docs.litellm.ai/docs/proxy/quick_start)** (see [Models](#models)) — required for an agent to reply
- **Docker Compose** or **Podman + podman-compose** to run Slack, the sandboxed shell, or the browser. ADK web can run with `uv` alone. `adk-server` and `slack-bot` build for `linux/amd64` by default; on Apple Silicon or other ARM hosts set `PLATFORM=linux/arm64` in `.env` to skip slow emulated builds
- **Node.js** and the **[Supabase CLI](https://supabase.com/docs/guides/cli)** (`npx supabase`), when you want hosted session memory and knowledge bases
- A **GitHub App** ([setup guide](docs/core_automation/github-app-setup-guide.md)) for git and pull requests
- A **Slack app** ([setup guide](docs/slackbot/SLACK_SETUP.md)) for the Slack interface

Compose publishes the API, ADK web, and browser ports on `127.0.0.1` only.
Keep the unauthenticated web UI and browser service private. Use an authenticated
gateway for remote access.

---

## Setup

### 1. Clone and install dependencies

```bash
git clone https://github.com/deriv/conductor.git
cd conductor
uv sync          # or: make sync
```

### 2. Configure environment files

```bash
cp .env.example .env
cp code_executor/.env.example code_executor/.env
cp slack_app/.env.slackapp.example slack_app/.env.slackapp
```

| File | Used by | What to set before that interface will answer |
|------|---------|-----------------------------------------------|
| `.env` | ADK web, `adk_server.py`, and Compose | `OPENAI_BASE_URL` and `OPENAI_API_KEY`. Add `ADK_INTERNAL_SERVICE_TOKEN` before Compose or Slack (`openssl rand -hex 32`). Add the Supabase URL and service-role key when you want hosted memory. GitHub App vars are only needed for git and pull requests |
| `code_executor/.env` | the `code-executor` container. Compose also loads this file into `adk-server` and `adk-web` | `CODE_EXECUTOR_SECRET`. Copy that same value into `.env` as `CODE_EXECUTOR_SECRET` when you run ADK web with `uv` and want shell tools |
| `slack_app/.env.slackapp` | the Slack bot. Compose injects it. `uv run python -m slack_app.app` loads it after `.env` | `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `ADK_BASE_URL`, and the same `ADK_INTERNAL_SERVICE_TOKEN` as `.env` |

You can start ADK web after the model keys are in `.env`. Supabase and the Slack file can wait until you want those interfaces. The full variable reference is [docs/ENVIRONMENT_VARIABLES.md](docs/ENVIRONMENT_VARIABLES.md).

### 3. Models

Conductor calls every model through an OpenAI-compatible **LiteLLM proxy** (`OPENAI_BASE_URL` / `OPENAI_API_KEY`). The default model names in [`src/config/settings.py`](src/config/settings.py) are **LiteLLM aliases**, not provider model IDs:

| Alias | Default for |
|-------|-------------|
| `code-junkie` | Slack orchestrator and most agents (`SLACK_ORCHESTRATOR_LLM_MODEL`, `BUSINESS_RULES_AGENT_MODEL`, `CODE_REVIEWER_AGENT_MODEL`, `SECURITY_REVIEWER_AGENT_MODEL`, `API_BUILDER_AGENT_MODEL`, `RELEASE_AUTOMATION_AGENT_MODEL`, `INCIDENT_INVESTIGATION_ORCHESTRATOR_MODEL`, `BUGHUNT_AGENT_MODEL`, …) |
| `grok-4.6` | `ISSUE_TO_PR_AGENT_MODEL`, `SPEC_AGENT_MODEL`, `SPEC_CODER_AGENT_MODEL` (also Modify-PR), `WEB_QUALITY_AUTOMATION_ENGINEER_MODEL`, `CONTEXT_SUMMARIZATION_MODEL` |
| `fast-cheap` | `SLACK_PROACTIVE_CLASSIFY_MODEL`, `RAG_QUERY_EXPANSION_MODEL` |
| `claude-sonnet-5` | `OPENAI_MODEL` |
| `text-embedding-3-large` | Embeddings (`ADK_MEMORY_EMBEDDING_MODEL`, `CORE_BRAIN_EMBEDDING_MODEL`, `RAG_EMBEDDING_MODEL`; 1536 dims) |

Either define these aliases (`model_name`) in your LiteLLM proxy config, or override the per-agent `*_MODEL` variables in `.env` with names your proxy serves — `.env.example` lists them all. The context-overflow fallback map (`litellm_context_fallback_extra` in `settings.py`) also refers to `claude-sonnet-5`, `grok-4.6` and `code-junkie`.

### 4. Set up Supabase

Skip this until you want hosted session memory or a knowledge base. ADK web can store the conversation in memory without it. Slack's in-thread history still works; durable session storage uses Supabase when the URL and service-role key are set.

From the repo root, link your project and apply the migrations in `supabase/migrations/`:

```bash
npx supabase link --project-ref <your-project-ref>
npx supabase db push
```

The migrations enable the `vector` (pgvector) extension used for embeddings. Use the project's **service-role** key for `CORE_AUTOMATION_SUPABASE_API_KEY` (server-side only). See [docs/supabase/CONFIGURATION.md](docs/supabase/CONFIGURATION.md) and [docs/supabase/sync-edge-functions.md](docs/supabase/sync-edge-functions.md) for the optional knowledge-base sync Edge Functions.

### 5. Set up ADK web

ADK web is the local UI. From the repo root, with `OPENAI_BASE_URL` and `OPENAI_API_KEY` set in `.env`:

```bash
ADK_WEB_DEV_AUTH=true uv run adk web --session_service_uri=patched-sqlite:// --memory_service_uri=memory://
```

1. Open the URL it prints (default [http://127.0.0.1:8000](http://127.0.0.1:8000)).
2. Pick an agent. Use `slack_orchestrator` when you want the engineer manager to route the request, or open a specialist directly (`code_reviewer`, `business_rules`, `discovery_agent`, and the other packages in the table above).
3. Send a message.

`patched-sqlite://` is registered by [`services.py`](services.py) when ADK web starts in this directory. It stores sessions in `.adk/session.db` and creates that folder on first use. `memory://` keeps conversation memory in process, so the UI works before Supabase is configured.

The ADK web server has no authentication, and `ADK_WEB_DEV_AUTH=true` makes every session a write-level developer. Keep it on localhost. Set that variable only on the `adk web` command line (Compose sets it on the `adk-web` service only); never put it in `.env`, which `adk-server` also loads.

Shell and git tools need the code executor. Browser tools need the browser service. Start both in Compose (published on `127.0.0.1:8001` and `127.0.0.1:18788`):

```bash
docker compose up --build code-executor openclaw-browser
```

Then uncomment these in `.env` (the secret must match `code_executor/.env`) and restart `adk web`:

```env
CODE_EXECUTOR_URL=http://localhost:8001
CODE_EXECUTOR_SECRET=<same value as code_executor/.env>
CODE_EXECUTOR_WORKSPACE_PATH=/workspace
BROWSER_SERVER_URL=http://localhost:18788
```

To run the UI in Compose instead (port `${ADK_WEB_PORT_EXTERNAL:-8080}`, memory via `ADK_MEMORY_SERVICE_URI`, default `memory://`):

```bash
docker compose up --build adk-web code-executor openclaw-browser
```

`make web` does the same with Podman. Compose uses in-process memory by default; set `ADK_MEMORY_SERVICE_URI=supabase://` and the Supabase variables in `.env` for durable memory.

Startup commands preserve existing volumes. To intentionally delete local
conversation and executor data, stop the stack and run `docker compose down -v`
(or `podman-compose down -v`).

### 6. Set up Slack

Slack reaches the same specialists. The bot calls `adk-server`, and the engineer manager (`slack_orchestrator`) routes each mention. You can run Slack on its own, or next to ADK web.

**Create the Slack app**

1. Follow [docs/slackbot/SLACK_SETUP.md](docs/slackbot/SLACK_SETUP.md). Create the app from [`slack_app/CONDUCTOR_APP_MANIFEST.json`](slack_app/CONDUCTOR_APP_MANIFEST.json), turn on Socket Mode, and install it to the workspace.
2. Copy the Bot User OAuth Token (`xoxb-…`) to `SLACK_BOT_TOKEN` and the app-level token (`xapp-…`, scope `connections:write`) to `SLACK_APP_TOKEN` in `slack_app/.env.slackapp`.
3. Set `OPENAI_BASE_URL` and `OPENAI_API_KEY` in that same file.
4. Set `ADK_INTERNAL_SERVICE_TOKEN` to the same value in `.env` and in `slack_app/.env.slackapp` (`openssl rand -hex 32`).
5. Leave `ADK_BASE_URL=http://127.0.0.1:8000` in `slack_app/.env.slackapp` when you start the processes yourself. Compose replaces that with `http://adk-server:8000`.
6. Say who may use the bot. In `slack_app/.env.slackapp`, set `CONDUCTOR_WRITE_USERS` to a comma-separated list of Slack profile emails (yours, to start), and `SLACK_AUTH_SECRET_KEY` (`openssl rand -hex 32`). `CONDUCTOR_READ_USERS` gives read-only access. Anyone else can only file an access request. With no list, the bot refuses every request. Organisations that use Okta can configure it instead; see [docs/slackbot/AUTH_SETUP.md](docs/slackbot/AUTH_SETUP.md).

**Start the bot**

Docker Compose:

```bash
docker compose up --build adk-server slack-bot code-executor openclaw-browser
```

Podman (`make slack-bot` builds those images one at a time and preserves existing volumes):

```bash
make slack-bot
```

Or two local processes:

```bash
uv run python adk_server.py        # terminal 1 — API the bot calls
uv run python -m slack_app.app     # terminal 2 — Slack Bolt, Socket Mode
```

| Service | Purpose |
|---------|---------|
| `adk-web` | ADK web UI, port `${ADK_WEB_PORT_EXTERNAL:-8080}` |
| `adk-server` | FastAPI backend the Slack bot calls, port `${ADK_SERVER_PORT:-8000}` |
| `slack-bot` | Slack Bolt (Socket Mode) |
| `code-executor` | Sandboxed command runner, port `8001` (localhost only) |
| `openclaw-browser` | Playwright browser (port 18788) |

**Check it in Slack**

1. Invite the app to a channel.
2. Run `/conductor-help` from the message composer (not inside a thread). Slack should show an ephemeral help reply.
3. Mention `@Conductor` in that channel, or open a DM with the app.

#### Run both interfaces

`adk web` and `adk_server.py` both listen on port 8000 by default, so they cannot share that port. Compose already splits them: ADK web on 8080, the Slack backend on 8000.

```bash
docker compose up --build adk-web adk-server slack-bot code-executor openclaw-browser
```

Locally, move ADK web off 8000 and leave the server there for the bot:

```bash
ADK_WEB_DEV_AUTH=true uv run adk web --port 8080 --session_service_uri=patched-sqlite:// --memory_service_uri=memory://
uv run python adk_server.py
uv run python -m slack_app.app
```

### Org skills (optional)

Syncing shared skills from an org skills repo is **disabled by default**. To enable it, point `"source"` in [`skills-lock.json`](skills-lock.json) at your skills repo (e.g. `git@github.com:your-org/org-skills.git`), adjust `"ref"` / `"skills"`, and set `ORG_SKILLS_SYNC_ENABLED=true`. Run a one-off sync with `uv run python scripts/sync_org_skills.py`.

---

## Adding a New Agent

1. Create a package (e.g. `my_agent/`) whose `agent.py` exposes `root_agent`, with `prompts/` and `tools/`.
2. Add an `AgentInfo` entry to `AGENT_REGISTRY` in [`src/config/agent_registry.py`](src/config/agent_registry.py) (display name, description, routing hint, `auth_name`, `slack_short_description`).
3. Register the lazy loader in `_SPECIALIST_LOADERS` in [`slack_orchestrator/specialists.py`](slack_orchestrator/specialists.py), and add the same `name → "package.module:attr"` entry to `_default_orchestrator_specialist_modules()` in [`src/config/settings.py`](src/config/settings.py).
4. If the agent is exposed on its own HTTP path, add the path to `_default_path_auth_configs()` (`PATH_AUTH_CONFIGS`) in `src/config/settings.py`.
5. Add any agent-specific settings (e.g. `MY_AGENT_MODEL`) to `src/config/settings.py`, plus tests under `tests/`.

The orchestrator roster and Slack App Home are generated from the registry. See the [New Agent Guide](.agents/skills/new-agent-guide/SKILL.md) for details.

---

## Connecting Low-Code Tools

### GoRules

Create a repo under `GITHUB_ORG` containing your [GoRules](https://gorules.io) decision tables (JDM files):
```env
BUSINESS_RULES_GITHUB_REPOSITORY=business-rules
```
The business rules agents can read, create, update, and delete decision tables, run simulations, and explain rule logic.

### BuildShip

Point the API Builder agents at the repo (under `GITHUB_ORG`) containing your [BuildShip](https://buildship.com) workflow definitions:
```env
API_BUILDER_GITHUB_REPOSITORY=api-workflows
```

### Datadog + incident.io

For the System Analysis agent (leave a key blank to disable that integration):
```env
CORE_DATADOG_MCP_URL=https://mcp.datadoghq.com/v1/mcp?toolsets=core,dashboards,widgets
CORE_DATADOG_API_KEY=...
CORE_DATADOG_APPLICATION_KEY=...
INCIDENT_IO_API_KEY=...
```

### GitHub workflows

GitHub Actions workflow YAML is not included in this repository. The guides under `docs/core_automation/` describe how those workflows were shaped (dispatch, rulesets, caller templates). Recreate them in your own org if you want the same automation.

---

## Security

- **ADK API**: every path except health checks and a few internal endpoints (which require `ADK_INTERNAL_SERVICE_TOKEN`) requires a **Cloudflare Access JWT** validated against `CF_ACCESS_TEAM_DOMAIN` / `CF_ACCESS_AUDIENCE_TAG` (per-path levels in `PATH_AUTH_CONFIGS`). The Slack bot authenticates with the shared `ADK_INTERNAL_SERVICE_TOKEN` instead. Put Cloudflare Access (or equivalent) in front of any internet-facing deployment; see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
- **Slack users**: authorized from the built-in email lists `CONDUCTOR_WRITE_USERS` (all agents) and `CONDUCTOR_READ_USERS` (only `CONDUCTOR_READ_ONLY_AGENTS`), or from Okta groups when Okta is configured. Anyone else can only file an access request. **With neither configured (the default), the bot fails closed and refuses user requests**; only bots listed in `SLACK_BOTS_USER_ID` are served, with the scopes in `SLACK_BOTS_SCOPES`.
- **Tool-level authorization**: write-capable tools deny calls without an authorization context (`AUTHZ_STRICT_MODE=true`, the default). The local ADK web UI is the one exception, via `ADK_WEB_DEV_AUTH=true`; never set that on a shared deployment.
- **GitHub**: short-lived per-org GitHub App installation tokens, restricted to `ALLOWED_GITHUB_ORGS`.
- **Human confirmation before writes**: in interactive sessions, posting a PR review or comment (code and security reviewers) and triggering a release workflow are blocked in code until a person replies "yes" to the draft or run summary the agent showed. Wording in a request cannot skip this; only GitHub Actions CI mode, cron jobs, and (for release workflows) senders in `RELEASE_AUTOMATION_UNATTENDED_SENDER_IDS` run unattended. Issue-to-PR implementation writes have their own, looser plan-approval gate. Reviewers never approve PRs unless `REVIEWER_ALLOW_APPROVE=true`. Details in [SECURITY.md](SECURITY.md#security-practices).
- **Sandboxing**: shell commands run in the separate `code-executor` container; production containers run with `read_only: true` and dropped capabilities.
- **Rate limiting**: SlowAPI on selected ADK server endpoints, keyed by user email or client IP. Behind a reverse proxy, set uvicorn's `FORWARDED_ALLOW_IPS` to the proxy addresses so the real client IP is used; `X-Forwarded-For` from anyone else is ignored.

See [SECURITY.md](SECURITY.md) to report vulnerabilities.

---

## Development

```bash
make test                 # uv run python -m pytest ./tests
uvx pre-commit run -a     # ruff + ruff-format + bandit (or `make pre-flight` with pre-commit installed)
```

---

## Where to go next

| You want to… | Read |
|--------------|------|
| Set up ADK web | This page, [Set up ADK web](#5-set-up-adk-web) |
| Set up Slack | This page, [Set up Slack](#6-set-up-slack), then [docs/slackbot/SLACK_SETUP.md](docs/slackbot/SLACK_SETUP.md) |
| Change the code | [docs/DEVELOPER_GUIDE.md](docs/DEVELOPER_GUIDE.md) and [CONTRIBUTING.md](CONTRIBUTING.md) |
| Create the GitHub App | [docs/core_automation/github-app-setup-guide.md](docs/core_automation/github-app-setup-guide.md) |
| Look up an environment variable | [docs/ENVIRONMENT_VARIABLES.md](docs/ENVIRONMENT_VARIABLES.md) |
| Deploy to a server | [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) |

ADK web and Slack talk to the same agents. Put environment-specific configuration in `.env` files and never commit them.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## License

MIT — see [LICENSE](LICENSE).

Bundled software and dependencies retain their own licenses. See
[third-party notices](THIRD_PARTY_NOTICES.md), including axe-core's MPL license
and corresponding source.

## Verification

Run the normal checks with `uv sync --locked`, `uv run ruff check .`,
`uv run ruff format --check .`, `uv run bandit -c pyproject.toml -r .`, and
`make test`. CI runs these checks plus full-history secret scanning, dependency
audits, real service startup, browser execution, and database migrations/tests.

For process-level checks without external credentials:

```bash
uv run python scripts/ci/smoke_runtime.py
npm ci --prefix src/browser
node src/browser/node_modules/playwright/cli.js install chromium
uv run python scripts/ci/smoke_runtime.py --browser
```

For real model checks, configure your proxy credentials, start `adk_server.py`,
and run:

```bash
uv run python scripts/ci/smoke_agent.py --env-file .env
uv run python scripts/ci/smoke_specialists.py --env-file .env
```

These checks make billable model requests. The first verifies a real tool call
and multi-turn session memory; the second exercises every registered
specialist's real model and tool schema, refusing unexpected tool execution.
Service-specific workflows additionally need their corresponding credentials
and data. See [release verification](docs/RELEASE_VERIFICATION.md) for the tested
scope and results.
