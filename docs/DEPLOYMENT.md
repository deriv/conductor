# Deploying Conductor

This guide runs Conductor on one Linux server with Docker Compose. It assumes the
[README setup](../README.md#setup) already works for you locally. The Compose file
is the only supported deployment; adapt it for other orchestrators yourself.

## What runs and what is exposed

| Service | Deploy it? | Network |
|---------|------------|---------|
| `adk-server` | Yes | `127.0.0.1:8000` on the host |
| `slack-bot` | Yes, for Slack | No inbound port: Socket Mode connects out to Slack |
| `code-executor` | Yes | `127.0.0.1:8001` on the host |
| `openclaw-browser` | Yes | `127.0.0.1:18788` on the host |
| `adk-web` | **No** | Unauthenticated dev UI. Keep it on your laptop |

A Slack-only deployment needs **no inbound traffic at all**: leave every port on
`127.0.0.1` and open nothing in the firewall. Expose `adk-server` only if
something other than the Slack bot must call its HTTP API, and then only behind
Cloudflare Access (see [Exposing the API](#exposing-the-api)).

## 1. Prepare the host

- Docker Engine with the Compose plugin (or Podman + podman-compose).
- Outbound HTTPS to Slack, GitHub, your LiteLLM proxy, Supabase and any
  integration you enable.
- On ARM hosts, set `PLATFORM=linux/arm64` in `.env`; the default is `linux/amd64`.
- About 4 GB RAM free; the browser container alone is capped at 2 GB.

```bash
git clone https://github.com/deriv/conductor.git
cd conductor
```

## 2. Supabase (required for a real deployment)

Without Supabase, `adk-server` keeps sessions in memory and loses them on every
restart, and memory, knowledge bases and cron jobs are off. Create a Supabase
project and apply the migrations:

```bash
npx supabase link --project-ref <your-project-ref>
npx supabase db push
```

Set **both** `CORE_AUTOMATION_SUPABASE_URL` and `CORE_AUTOMATION_SUPABASE_API_KEY`
(service-role key) in `.env`; the server refuses to start with only one. Details:
[supabase/CONFIGURATION.md](supabase/CONFIGURATION.md).

## 3. Environment files

```bash
cp .env.example .env
cp code_executor/.env.example code_executor/.env
cp slack_app/.env.slackapp.example slack_app/.env.slackapp
chmod 600 .env code_executor/.env slack_app/.env.slackapp
```

| Set | Where |
|-----|-------|
| `ENVIRONMENT=production` | `.env` |
| `OPENAI_BASE_URL`, `OPENAI_API_KEY` | `.env` and `slack_app/.env.slackapp` |
| `ADK_INTERNAL_SERVICE_TOKEN` (`openssl rand -hex 32`), same value | `.env` and `slack_app/.env.slackapp` |
| `CODE_EXECUTOR_SECRET` (`openssl rand -hex 32`) | `code_executor/.env` (Compose passes it to `adk-server`) |
| Supabase URL and service-role key | `.env` |
| GitHub App (`GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, `ALLOWED_GITHUB_ORGS`) | `.env` and `code_executor/.env`; see the [GitHub App guide](core_automation/github-app-setup-guide.md) |
| `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `CONDUCTOR_WRITE_USERS` / `CONDUCTOR_READ_USERS` or Okta, `SLACK_AUTH_SECRET_KEY` | `slack_app/.env.slackapp`; see [slackbot/SLACK_SETUP.md](slackbot/SLACK_SETUP.md) |
| `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUDIENCE_TAG` | `.env`. Set both to your real Access app, or empty both if only the Slack bot calls the API |

Never set `ADK_WEB_DEV_AUTH` on a server. Leave `AUTHZ_STRICT_MODE=true`.
Every other variable is in [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md).

## 4. Start

```bash
docker compose up -d --build adk-server slack-bot code-executor openclaw-browser
```

Check it:

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/health
docker compose logs -f adk-server slack-bot
```

`/health` returns 503 while a configured cron scheduler or CI job poller failed
to start; the logs say which. Then run `/conductor-help` in Slack and mention
`@Conductor` in a channel the app is in.

Optional end-to-end check from a checkout with `uv` (billable model calls):

```bash
uv run python scripts/ci/smoke_agent.py --env-file .env
```

## Exposing the API

Skip this for Slack-only use. Otherwise, every non-health path on `adk-server`
requires a Cloudflare Access JWT validated against `CF_ACCESS_TEAM_DOMAIN` and
`CF_ACCESS_AUDIENCE_TAG`, so put a
[Cloudflare Access application](https://developers.cloudflare.com/cloudflare-one/applications/configure-apps/self-hosted-public-app/)
in front of it, for example with a
[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)
from the host to `http://127.0.0.1:8000`. Keep the Compose port bound to
`127.0.0.1`; the tunnel reaches it locally.

If a reverse proxy or load balancer sits in front instead, set
`FORWARDED_ALLOW_IPS` to its addresses so rate limiting sees real client IPs,
and set `CORS_ORIGINS` only if a browser front end calls the API.

Never expose `code-executor` (it runs shell commands) or `openclaw-browser`.

## Upgrading

```bash
git pull
npx supabase db push   # apply new migrations first
docker compose up -d --build adk-server slack-bot code-executor openclaw-browser
```

`adk-server` drains in-flight streams on SIGTERM. Restarts keep the Docker
volumes; durable state (sessions, memory, knowledge bases, cron jobs) lives in
Supabase, so back that up rather than the volumes. `docker compose down -v`
deletes the local volumes (executor workspaces, browser media, caches).

## Security checklist

- [ ] Only the ports above, all on `127.0.0.1`; firewall closed to inbound unless you expose the API through Access.
- [ ] `adk-web` not running on the server; `ADK_WEB_DEV_AUTH` unset.
- [ ] Slack user lists or Okta configured (with neither, the bot refuses everyone).
- [ ] Env files `chmod 600` and not committed.
- [ ] GitHub App restricted with `ALLOWED_GITHUB_ORGS`.
- [ ] Read [SECURITY.md](../SECURITY.md) and [slackbot/PROMPT_SAFETY.md](slackbot/PROMPT_SAFETY.md).
