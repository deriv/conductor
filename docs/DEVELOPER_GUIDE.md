# Developer guide

This page is for people changing Conductor. If you only want to run it, start with the [README](../README.md).

## What you are looking at

Conductor is a set of specialist agents with two interfaces. **ADK web** (`uv run adk web` from the repo root) lists every top-level package that exposes `root_agent` in `agent.py`. **Slack** mentions `@Conductor`: `slack_app/` calls `adk_server.py`, and the engineer manager routes to those same specialists. Setup for both is in the [README](../README.md#5-set-up-adk-web).

```
ADK web  →  <agent package>/agent.py     one specialist (root_agent)
Slack    →  slack_app/                   Bolt + Socket Mode
         →  adk_server.py                FastAPI + Google ADK
         →  slack_orchestrator/          engineer manager
         →  code_executor/               sandboxed shell and git
         →  Supabase                     sessions, memory, knowledge bases when configured
```

## Repository map

| Path | What lives here |
|------|-----------------|
| `slack_app/` | Slack app: events, authorization, message formatting |
| `slack_orchestrator/` | Engineer manager prompt and specialist routing |
| `src/config/agent_registry.py` | Roster of specialists. Slack home, routing, and auth names come from here |
| `src/config/settings.py` | Every environment variable and its default |
| `src/adk/` | Server runtime, auth context, artifacts |
| `src/tools/` | Tools shared by more than one agent |
| `<agent>/` | One specialist. `agent.py` exposes `root_agent` |
| `code_executor/` | The sandboxed command runner |
| `supabase/` | SQL migrations and optional sync Edge Functions |
| `tests/` | pytest suite, mirroring the package layout |
| `docs/` | Setup and workflow guides |

Top-level packages such as `code_reviewer/`, `issue_to_pr_agent/`, `business_rules/`, and `discovery_agent/` are specialists. Each one is optional at runtime: leave its API keys empty and that integration stays off.

## Request path

ADK web loads `root_agent` from the package you select and runs that agent in-process. Session state stays in the service you passed (`patched-sqlite://` locally).

The Slack path is:

1. Slack delivers an event to `slack_app/`.
2. The bot calls `adk-server` with `X-Internal-Service-Token`.
3. The engineer manager (`slack_orchestrator`) reads `AGENT_REGISTRY` and delegates to one specialist.
4. The specialist calls tools. Shell and git run in `code-executor`, not in the API process.
5. Session state is stored in Supabase when that backend is configured.

Other HTTP clients can call `adk-server` with a Cloudflare Access JWT instead of the internal token. Paths and required auth are in `PATH_AUTH_CONFIGS` inside `src/config/settings.py`.

## Run it locally

Prerequisites and the first-run commands are in the [README](../README.md#setup). Day to day:

```bash
uv sync
make test                          # pytest
uvx pre-commit run -a              # ruff, ruff-format, bandit

# ADK web. Open the URL it prints.
ADK_WEB_DEV_AUTH=true uv run adk web --session_service_uri=patched-sqlite:// --memory_service_uri=memory://
```

Shell and browser tools need the matching Compose services (`code-executor`, `openclaw-browser`) and the host URLs in `.env`; see the [README](../README.md#5-set-up-adk-web). Slack needs the app from [docs/slackbot/SLACK_SETUP.md](slackbot/SLACK_SETUP.md), then the bot and its API, either as two local processes:

```bash
uv run python adk_server.py          # API the Slack bot calls, port 8000
uv run python -m slack_app.app       # needs slack_app/.env.slackapp
```

or in Compose (not both: each binds port 8000):

```bash
docker compose up --build adk-server slack-bot code-executor openclaw-browser
```

ADK web also defaults to port 8000. To run it beside the Slack server, pass `--port 8080`. Full steps for both interfaces are in the [README](../README.md#5-set-up-adk-web).

Copy `.env.example` to `.env` before that. Generate `ADK_INTERNAL_SERVICE_TOKEN` with `openssl rand -hex 32`. The same internal token must be in `slack_app/.env.slackapp`.

Variable meanings are in [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md). Defaults live in `src/config/settings.py`. If the two disagree, the settings class is the authority.

## Add or change a specialist

Follow [CONTRIBUTING.md](../CONTRIBUTING.md#adding-a-new-agent) and the new-agent skill in `.agents/skills/new-agent-guide/SKILL.md`. The short version:

1. Create a package whose `agent.py` defines `root_agent`.
2. Add an `AgentInfo` entry to `AGENT_REGISTRY`.
3. Register the lazy loader in `slack_orchestrator/specialists.py` and the matching entry in `src/config/settings.py`.
4. Add tests under `tests/`.

Do not hand-edit the orchestrator roster. It is rendered from the registry.

## Integrations you configure, not ones that ship data

Nothing in this repository is a live customer system. You point Conductor at yours:

| Integration | What to set | If you skip it |
|-------------|-------------|----------------|
| LiteLLM proxy | `OPENAI_BASE_URL`, `OPENAI_API_KEY` | Agents cannot call a model |
| GitHub App | `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_ORG`, `ALLOWED_GITHUB_ORGS` | No git, issues, or pull requests. The code review, security review, issue-to-PR, spec coder, modify-PR, release, GitHub Project and bug hunt specialists are hidden |
| Supabase | `CORE_AUTOMATION_SUPABASE_URL`, `CORE_AUTOMATION_SUPABASE_API_KEY` | No session memory. The API reference and read-only business-rules / API Builder specialists are hidden |
| GoRules | `GITHUB_ORG`, `BUSINESS_RULES_GITHUB_REPOSITORY` (plus the GitHub App) | The write-access business-rules specialist is hidden |
| BuildShip | `API_BUILDER_GITHUB_REPOSITORY` (plus the GitHub App) | The write-access API Builder specialist is hidden |
| Datadog, incident.io, BigQuery, PostHog | The matching keys in `.env.example` | System Analysis is hidden when none of them is set; otherwise each missing tool reports itself as not configured |
| ClickUp, Okta, Langfuse, TestMu | The matching keys in `.env.example` | That tool reports itself as not configured |

A hidden specialist is left out of the orchestrator's team, the Slack classifier and the App Home tiles, and the orchestrator cannot transfer to it. It is told which specialists are not set up (and what they need) so it can say so. The rules live in `src/config/agent_availability.py`. ADK web still lists every package. The post-deploy health check reports an integration with none of its settings as `skipped (not configured)`; one with only some of them fails.
| Design system | `SPEC_AGENT_DESIGN_SYSTEM_README_URL` and `SPEC_CODER_DESIGN_SYSTEM_PACKAGES` | Planning still works; UI agents do not assume a design system |
| Second mobile app | `SECONDARY_APP_REPO` and the `MOBILE_TOOL_SECONDARY_*` ids | Discovery tests one app |

The read-only business-rules agent reads one GoRules repository. Put your decision tables in the repo named by `BUSINESS_RULES_GITHUB_REPOSITORY`.

## Secrets

- Commit `.env.example`. Never commit `.env`, private keys, or service-role keys.
- GitHub access uses short-lived App installation tokens. Do not add a personal access token for agent git operations.
- Logs go through `src/logging/sanitizer.py`. Do not print tokens, keys, or raw authorization headers.
- The discovery (QA) agent keeps test-account credentials in **one shared store for the whole deployment** (`storage_app_states`, `app_name='discovery_agent'`, `user_email='shared'`; see `discovery_agent/memory_storage.py`). Every write-level user and every entry point (Slack, cron, CI) reads and can overwrite the same entries. This is intentional so scheduled runs can reuse them. Store only dedicated test accounts there, never personal or production credentials. Use a separate deployment if teams must not share them.
- `adk web` has no authentication. With `ADK_WEB_DEV_AUTH=true` every session gets write access, so keep it on `127.0.0.1`.

## Tests

```bash
uv run python -m pytest ./tests
uv run python -m pytest tests/business_read_only tests/read_only_agents
```

Prefer the smallest directory that covers your change. Run the full suite and Bandit locally before you open a pull request. GitHub Actions workflow files are not included in this repository.

