# Environment Variables Configuration

This document describes the most important environment variables read by the Conductor server application. The authoritative list (with defaults) is the `Settings` class in [`src/config/settings.py`](../src/config/settings.py); anything defined there can be overridden by an environment variable of the same name.

## Table of Contents

- [Required Variables](#required-variables)
- [AI/LLM Configuration](#aillm-configuration)
- [Supabase Configuration](#supabase-configuration)
- [GitHub Configuration](#github-configuration)
- [Bot Configuration](#bot-configuration)
- [Deployment Configuration](#deployment-configuration)
- [Security Configuration](#security-configuration)
- [Slack Bot Configuration](#slack-bot-configuration)
- [Monitoring & Observability](#monitoring--observability)
- [Documentation & RAG](#documentation--rag)
- [Org Skills Sync](#org-skills-sync)

---

## Required Variables

The app starts with an empty environment, but these are needed for any useful deployment:

| Variable | Description | Example | Where to Set |
|----------|-------------|---------|--------------|
| `OPENAI_BASE_URL` (alias `LITELLM_BASE_URL`) | OpenAI-compatible LLM endpoint (typically a LiteLLM proxy) | `https://your-llm-api.example.com` | environment |
| `OPENAI_API_KEY` (alias `LITELLM_API_KEY`) | API key for that endpoint | `sk-...` | Secret |
| `CORE_AUTOMATION_SUPABASE_URL` / `CORE_AUTOMATION_SUPABASE_API_KEY` | Supabase project for sessions, KB and agent artifacts | `eyJhbGci...` | Secret |
| `CONDUCTOR_GITHUB_APP_ID` / `CONDUCTOR_GITHUB_APP_PRIVATE_KEY` (aliases `GITHUB_APP_ID` / `GITHUB_APP_PRIVATE_KEY`; `GITHUB_APP_CLIENT_ID` also sets the app id) | GitHub App credentials used for all GitHub API and git operations | — | Secret |
| `ADK_INTERNAL_SERVICE_TOKEN` | Shared secret for Slack bot → ADK server calls. Required by `docker-compose.yml` | — | Secret |

> GitHub access uses short-lived GitHub App installation tokens (see [`src/github_app/`](../src/github_app/__init__.py) and the [GitHub App setup guide](core_automation/github-app-setup-guide.md)). A static `GH_TOKEN` personal access token is **not** read by the server; the app sets `GH_TOKEN` itself per `gh` CLI call.

---

## AI/LLM Configuration

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `BUSINESS_RULES_AGENT_MODEL` | Primary AI model for business rules | `code-junkie` | environment |
| `BUSINESS_RULES_AGENT_TEMPERATURE` | Temperature for agent model | `0.0` | environment |
| `BUSINESS_RULES_AGENT_EXTRA_HEADERS` | Extra headers for API calls | `{}` | environment |
| `CONTEXT_SUMMARIZATION_MODEL` | Model for context summarization (bare Claude id or full LiteLLM string) | `grok-4.6` | environment |
| `CONTEXT_SUMMARIZATION_TEMPERATURE` | Temperature for summarization | `0.0` | environment |
| `SESSION_NAME_GENERATOR_MODEL` | LLM model for generating session names | `code-junkie` | environment |
| `MAX_CONTEXT_TOKENS` | Maximum context tokens (summarization trigger) | `150000` | environment |
| `MAX_TOKEN_LENGTH` | Maximum token length for tool results / guards | `100000` | environment |
| `ADK_MAX_LLM_CALLS` | Hard cap on model turns per ADK run | `5000` | environment |
| `MAX_LINES_LIMIT` | Maximum lines to process | `500` | environment |
| `OPENAI_BASE_URL` | LiteLLM base URL (alias `LITELLM_BASE_URL`) | *(empty)* | environment |
| `BUSINESS_READ_ONLY_LEAF_AGENT_MODEL` | Model for read-only GoRules leaf agents | `code-junkie` | environment |
| `API_BUILDER_READONLY_AGENT_MODEL` | Model for read-only BuildShip leaf agents | `code-junkie` | environment |
| `BUSINESS_READ_ONLY_ORCHESTRATOR_MODEL` | Model for read-only orchestrator routing | `code-junkie` | environment |
| `SLACK_ORCHESTRATOR_LLM_MODEL` | Model for Slack `engineer_manager` (Anthropic id or LiteLLM alias) | `code-junkie` | environment |
| `ISSUE_TO_PR_AGENT_MODEL` / `SPEC_AGENT_MODEL` / `SPEC_CODER_AGENT_MODEL` | Models for the issue-to-PR, spec and spec-coder agents | `grok-4.6` | environment |
| `CODE_REVIEWER_AGENT_MODEL` / `SECURITY_REVIEWER_AGENT_MODEL` / `BUGHUNT_AGENT_MODEL` | Models for review / bughunt agents | `code-junkie` | environment |
| `REVIEWER_ALLOW_APPROVE` | Let the code/security reviewers post an `APPROVE` review. When `false`, an approve request is posted as a comment | `false` | environment |
| `RELEASE_AUTOMATION_UNATTENDED_SENDER_IDS` | Comma-separated signed Slack sender identities (whitelisted bot ids from `SLACK_BOTS_USER_ID`, or user emails) that may trigger release workflows without a person replying "yes". Cron runs are always unattended | *(empty)* | environment |
| `THINKING_MODE_ENABLED` | Master switch for Anthropic / LiteLLM extended thinking | `false` | environment |
| `THINKING_BUDGET_TOKENS` | Extended-thinking token budget when enabled | `2000` | environment |
| `THINKING_LITELLM_ENABLED` | Enable thinking for LiteLLM-routed agents | `false` | environment |
| `THINKING_ANTHROPIC_ORCHESTRATOR_ENABLED` | Thinking for direct-Anthropic orchestrator | `false` | environment |
| `THINKING_ANTHROPIC_DISCOVERY_ENABLED` | Thinking for direct-Anthropic discovery | `false` | environment |
| `LLM_COST_TRACKING_ENABLED` | Log per-turn token counts (USD from Langfuse when enabled) | `true` | environment |
| `ANTHROPIC_PROMPT_CACHE_ENABLED` | `anthropic-beta` + cache breakpoints (native SDK) | `true` | environment |
| `LITELLM_ANTHROPIC_PROMPT_CACHE_ENABLED` | LiteLLM `cache_control_injection_points` passthrough | `true` | environment |
| `ORCHESTRATOR_AGENT_TEAM_FILTER` | Comma-separated sub-agent auth names to load (empty = all) | *(empty)* | environment |
| `GORULES_BEST_PRACTICES_MAX_CHARS` | Optional max characters for injected GoRules best-practices; omit or unset for **no** truncation | *(unset / none)* | environment |

**Model names are LiteLLM proxy aliases.** Defaults such as `code-junkie`, `grok-4.6` and `fast-cheap` are model-group aliases that must exist on *your* LiteLLM proxy (or be replaced). Every agent has its own `<AGENT>_MODEL` setting in `src/config/settings.py`, so you can override models per agent without code changes.

**LiteLLM proxy:** response caching for idempotent traffic is configured on the proxy, not in this app. Context-window fallback for Sonnet-class models is merged from settings into every ``LiteLlm`` built via ``build_litellm_model`` (non-agent auxiliary paths).

---

## Supabase Configuration

### Main Supabase Instance

| Variable | Description | Example | Type |
|----------|-------------|---------|------|
| `SUPABASE_URL` | Main Supabase project URL | `https://your-project-ref.supabase.co` | environment |
| `SUPABASE_API_KEY` | Main Supabase service role key | `eyJhbGci...` | Secret |
| `SUPABASE_EMAIL` | Optional: Supabase auth email | `user@example.com` | Secret |
| `SUPABASE_PASSWORD` | Optional: Supabase auth password | `password` | Secret |

### Conversation History Supabase (Required)

These variables configure a dedicated or shared Supabase instance for conversation/session storage.

| Variable | Description | Example | Type |
|----------|-------------|---------|------|
| `CORE_AUTOMATION_SUPABASE_URL` | Conversation history Supabase URL | `https://your-project-ref.supabase.co` | environment |
| `CORE_AUTOMATION_SUPABASE_API_KEY` | Conversation history service role key | `eyJhbGci...` | **Secret** ⚠️ |

> **Important:** `CORE_AUTOMATION_SUPABASE_API_KEY` is a server-side secret. Put it in `.env` locally or in your secret manager. Never commit it or expose it to browsers.

---

## GitHub Configuration

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `GITHUB_ORG` | GitHub organization (e.g. `your-org`) | *(empty)* | environment |
| `GITHUB_USERNAME` | GitHub username for commits (e.g. `ci-system-your-org`) | *(empty)* | environment |
| `GIT_USER_EMAIL` | Git user email | *(empty)* | environment |
| `BUSINESS_RULES_GITHUB_REPOSITORY` | Repository name | `business-rules` | environment |
| `ALLOWED_GITHUB_ORGS` | Comma-separated allowed orgs (e.g. `your-org`) | *(empty)* | environment |
| `CONDUCTOR_GITHUB_APP_ID` | GitHub App ID (aliases `GITHUB_APP_ID`, `GITHUB_APP_CLIENT_ID`) | — | **Secret** |
| `CONDUCTOR_GITHUB_APP_PRIVATE_KEY` | GitHub App private key PEM (alias `GITHUB_APP_PRIVATE_KEY`) | — | **Secret** |

Services never read SSH keys from environment variables. For git-over-SSH in
`code-executor`, mount a deploy key file at `/home/appuser/.ssh/id_ed25519`
instead (env vars leak via `printenv`, `/proc/<pid>/environ` and
`docker inspect`). `PRIVATE_SSH_KEY` / `PUBLIC_SSH_KEY` exist only as GitHub
Actions secrets for `scripts/ci/prepare_ssh_key.py`.

---

## Bot Configuration

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `BOT_ID` | Bot identifier | `conductor` | environment |
| `BOT_SLACK_HANDLE` | Slack handle | `@Conductor` | environment |
| `BOT_ENVIRONMENT` | Deployment environment | `development` | environment |

---

## Deployment Configuration

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `HOST` | Server host | `0.0.0.0` | environment |
| `ADK_SERVER_PORT` | Port `adk_server.py` and docker-compose bind | `8000` | environment |
| `PORT` | Settings field; **not** the listen port (`adk_server.py` reads `ADK_SERVER_PORT`) | `8000` | environment |
| `ENVIRONMENT` | Application environment | `development` | environment |
| `LOG_LEVEL` | Logging level | `INFO` | environment |
| `CORS_ORIGINS` | Comma-separated allowed CORS origins (empty = deny all) | *(empty)* | environment |
| `TEMP_PATH` | Temporary file path | `/tmp` | environment |
| `CODE_EXECUTOR_URL` | Code executor base URL. Compose sets `http://code-executor:8001`; from the host use `http://localhost:8001` | *(empty — shell tools fail)* | environment |
| `CODE_EXECUTOR_SECRET` | Shared secret with the executor; must match `code_executor/.env` | *(empty)* | **Secret** |
| `CODE_EXECUTOR_WORKSPACE_PATH` | The executor's workspace root: `/workspace` for the Compose container, `/tmp` for a bare-metal executor | `/tmp` | environment |
| `BROWSER_SERVER_URL` | Playwright browser service. Compose sets `http://openclaw-browser:18788`; from the host use `http://localhost:18788` | `http://openclaw-browser:18788` | environment |

Running on a server: see [DEPLOYMENT.md](DEPLOYMENT.md).

---

## Security Configuration

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `ALLOWED_DOMAINS` | Comma-separated list of allowed domains for network operations | `api.github.com,raw.githubusercontent.com,github.com,api.clickup.com` | environment |
| `ALLOWED_PATHS` | Comma-separated list of allowed filesystem paths for file operations | `/tmp` | environment |

**ALLOWED_DOMAINS** - Controls which domains the agent tools can access for network operations:
- Required: `api.github.com`, `github.com`, `raw.githubusercontent.com`
- Optional: Add custom domains as needed (e.g., `your-llm-api.com`)

**ALLOWED_PATHS** - Controls which filesystem paths the agent tools can access:
- Production: `/tmp` only (most secure)
- Local macOS: `/tmp,/var/folders,/private/var` (for temporary repository cloning)
- Local Linux: `/tmp` (sufficient for most operations)
- **Important**: Use `/var/folders` (not `/var`) on macOS to allow temp directories without exposing `/var` itself
- **Never allow**: `/etc`, `/root`, `/.ssh`, `/.env`, user home directories

### Authentication (Cloudflare Access / internal tokens)

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `CF_ACCESS_TEAM_DOMAIN` | Cloudflare Access team domain used to validate `Cf-Access-Jwt-Assertion` JWTs (e.g. `https://yourteam.cloudflareaccess.com`) | *(empty)* | environment |
| `CF_ACCESS_AUDIENCE_TAG` | Cloudflare Access application audience (AUD) tag | *(empty)* | environment |
| `ADK_INTERNAL_SERVICE_TOKEN` | Shared secret for Slack bot → ADK server internal calls (must match on both services) | *(empty)* | **Secret** |
| `PATH_AUTH_CONFIGS` | JSON list overriding the per-path auth rules in `auth_middleware` | built-in defaults | environment |
| `AUTHZ_STRICT_MODE` | Deny write-capable tools when no authorization context is bound | `true` | environment |
| `ADK_WEB_DEV_AUTH` | Local `adk web` only: give every session write access to all agents. Set on the command line or the Compose `adk-web` service, **never** in `.env` or on adk-server/slack-bot | `false` | environment |
| `FORWARDED_ALLOW_IPS` | Uvicorn: proxy IPs whose `X-Forwarded-For` is trusted for the client IP (rate limiting). Set to your ingress/load balancer addresses | `127.0.0.1` | environment |

> **Security Note**: These settings use an **allowlist-first approach** where paths in `ALLOWED_PATHS` are permitted even if they contain patterns from the blocklist. This allows safe temporary directories like `/var/folders/...` while still blocking direct access to `/var`.

---

## Slack Bot Configuration

### Slack user authorization (built-in)

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `CONDUCTOR_WRITE_USERS` | Comma-separated Slack profile emails with write access to all agents | *(empty)* | environment |
| `CONDUCTOR_READ_USERS` | Comma-separated Slack profile emails with read access (only `CONDUCTOR_READ_ONLY_AGENTS`) | *(empty)* | environment |
| `CONDUCTOR_READ_ONLY_AGENTS` | Agents read-level users can reach (alias `OKTA_READ_ONLY_AGENTS`) | `business_read_only,api_builder_readonly,api_agent,slack_orchestrator` | environment |

With no lists and no Okta, the Slack bot fails closed. Okta, when configured, takes precedence. See [docs/slackbot/AUTH_SETUP.md](slackbot/AUTH_SETUP.md).

### Okta Authorization (optional)

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `OKTA_DOMAIN` | Okta domain for user authorization (e.g. `https://your-domain.okta.com`) | *(empty)* | environment |
| `OKTA_API_TOKEN` | Okta API token for authorization checks | - | Secret |
| `OKTA_READ_GROUP` | Okta group name for read-only access | `conductor read` | environment |
| `OKTA_WRITE_GROUP` | Okta group name for full write access | `conductor write` | environment |

### Okta Rate Limiting

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `OKTA_RATE_LIMIT_MAX_REQUESTS` | Maximum Okta API requests per user per window | `20` | environment |
| `OKTA_RATE_LIMIT_WINDOW` | Rate limit window in seconds | `60` | environment |

The rate limiting prevents DoS attacks via spam mentions by limiting how many Okta API calls can be made per user within a time window.

### Okta Authorization Timeout

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `OKTA_AUTHORIZATION_TIMEOUT` | Timeout for authorization checks in seconds | `10.0` | environment |

Prevents the Slack bot from being blocked if Okta is slow or unresponsive. If an authorization check takes longer than the timeout, access is denied with a user-friendly error message.

#### TOCTOU Protection

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `SLACK_AUTH_SECRET_KEY` | Secret key for HMAC signing of authorization data | - | Secret |
| `SLACK_AUTH_DATA_TTL` | Time-to-live for auth data in seconds | `300` | environment |

The `SLACK_AUTH_SECRET_KEY` is used to cryptographically sign authorization data when passed between threads, preventing Time-of-Check-Time-of-Use (TOCTOU) attacks. Generate a secure key with: `openssl rand -hex 32`. The `SLACK_AUTH_DATA_TTL` defines how long authorization data remains valid (default 5 minutes).

### Slack Bot Messages

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `SLACK_BOT_TOKEN` | Slack bot OAuth token | - | Secret |
| `SLACK_APP_TOKEN` | Slack app-level token for socket mode | - | Secret |
| `ADK_BASE_URL` | Base URL for ADK service (e.g. `http://adk-server:8000` in compose, `http://localhost:8000` locally) | *(unset)* | environment |
| `ADK_AGENT_APP_NAME` | ADK agent application name | `slack_orchestrator` | environment |
| `SLACKBOT_TIMEOUT` | Request timeout in seconds | `86400` | environment |
| `SLACK_STATUS_ENABLED` | Enable Slack typing indicator | `True` | environment |

Proactive channel watch (`SLACK_PROACTIVE_*`) is configured on the Slack bot only — see `slack_app/.env.slackapp.example`.

---

## Monitoring & Observability

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `ENABLE_LANGFUSE` | Enable Langfuse monitoring | `false` | environment |
| `LANGFUSE_BASE_URL` | Langfuse server URL | `https://cloud.langfuse.com` | environment |
| `LANGFUSE_PUBLIC_KEY` | Langfuse public key | `pk-lf-...` | Secret |
| `LANGFUSE_SECRET_KEY` | Langfuse secret key | `sk-lf-...` | Secret |

---

## Documentation & RAG

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `GORULES_DOCS_FOLDER` | GoRules documentation folder | `docs/gorules/documentations` | environment |
| `GORULES_BEST_PRACTICES_FOLDER` | Best practices folder | `docs/gorules/best_practices` | environment |
| `BUILDSHIP_DOCS_FOLDER` | BuildShip documentation folder | `docs/buildship/documentations` | environment |
| `RAG_SCORE_THRESHOLD` | RAG score threshold | `0.1` | environment |
| `RAG_TOP_K` | Number of RAG results | `10` | environment |

`docs/gorules/documentations` and `docs/buildship/documentations` are not committed (vendor docs); populate them locally with `scripts/gorules/crawl_gorules_documentation.py` and `scripts/buildship/crawl_buildship_documentation.py`.

---

## Org Skills Sync

| Variable | Description | Default | Type |
|----------|-------------|---------|------|
| `ORG_SKILLS_GIT_URL` | Git URL of your org-level skills repository | *(empty)* | environment |
| `ORG_SKILLS_REF` | Branch/ref to sync | `main` | environment |
| `ORG_SKILLS_SYNC_ENABLED` | Run the background org-skills syncer. Enable only after pointing `skills-lock.json` `source` (or `ORG_SKILLS_GIT_URL`) at a skills repo your GitHub App can read | `false` | environment |
| `ORG_SKILLS_SYNC_INTERVAL_SECONDS` | Sync interval | `300` | environment |
| `ORG_SKILLS_SYNC_ON_STARTUP` | Sync once at startup | `true` | environment |

---

## Local Development (.env file)

For local development, create a `.env` file in the project root:

```bash
# Copy the example file
cp .env.example .env

# Edit with your actual values
nano .env
```

### Required Variables in .env.example

Make sure your `.env.example` includes the conversation history configuration and security settings. Add these sections if they're missing:

```bash
# Security Configuration
ALLOWED_DOMAINS=api.github.com,raw.githubusercontent.com,github.com,your-llm-api.example.com
ALLOWED_PATHS=/tmp

# Conversation History Supabase (Required)
CORE_AUTOMATION_SUPABASE_URL=https://your-conversation-project.supabase.co
CORE_AUTOMATION_SUPABASE_API_KEY=eyJhbGci...
```

### Complete .env Example

Copy [`.env.example`](../.env.example) rather than maintaining a second sample here. That file is the
checked-in template (`ADK_INTERNAL_SERVICE_TOKEN`, `ADK_SERVER_PORT`, `GITHUB_APP_ID` aliases,
LiteLLM model aliases, and the common integrations). Fill in the values; do not commit `.env`.

---

## Environment-Specific Examples

### Development

```bash
ENVIRONMENT=development
LOG_LEVEL=DEBUG
ENABLE_LANGFUSE=false
CORE_AUTOMATION_SUPABASE_URL=https://dev-conversations.supabase.co
BOT_ENVIRONMENT=development
# Allow temp paths for local testing and repository cloning
# macOS: /tmp,/var/folders,/private/var
# Linux: /tmp
ALLOWED_PATHS=/tmp
```

### Staging

```bash
ENVIRONMENT=staging
LOG_LEVEL=INFO
ENABLE_LANGFUSE=true
CORE_AUTOMATION_SUPABASE_URL=https://staging-conversations.supabase.co
BOT_ENVIRONMENT=staging
```

### Production

```bash
ENVIRONMENT=production
LOG_LEVEL=INFO
ENABLE_LANGFUSE=true
CORE_AUTOMATION_SUPABASE_URL=https://prod-conversations.supabase.co
BOT_ENVIRONMENT=production
# Production should use minimal paths for security
ALLOWED_PATHS=/tmp
ALLOWED_DOMAINS=api.github.com,raw.githubusercontent.com,github.com,your-llm-api.example.com
```

---

## Validation

Most settings have safe defaults, so missing values surface when the feature that needs them is first used. For example, the Supabase-backed tools raise:

```
ValueError: CORE_AUTOMATION_SUPABASE_API_KEY must be set for Supabase KB tools.
```

To verify your configuration loads before deployment:

```bash
uv run python -c "from src.config.settings import settings; print('Config OK')"
```

---

## Troubleshooting

### Missing Environment Variables

**Error:** `CORE_AUTOMATION_SUPABASE_API_KEY must be set ...`

**Solution:** Add the variable to your `.env` file (see [Local Development](#local-development-env-file)) and restart the process that reads it.

---

## See Also

- [Supabase Configuration Guide](supabase/CONFIGURATION.md)
- [Security Policy](../SECURITY.md)
