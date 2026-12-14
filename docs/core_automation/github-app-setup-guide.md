# GitHub App setup guide

> GitHub Actions workflow YAML is not included in this repository. Paths below name the files you would add in your own org.

One-time setup for the **Conductor Automation** GitHub App. Git operations use short-lived installation tokens from this App. There is no per-repo PAT and no public webhook ingress. Optional **SSH deploy keys** remain supported for `git@github.com` clones: in code-executor, mount the key file at `/home/appuser/.ssh/id_ed25519` (never pass it as an environment variable); in CI, use the `PRIVATE_SSH_KEY` / `PUBLIC_SSH_KEY` Actions secrets.

## 1. Create the App

In the `your-org` org: **Settings → Developer settings → GitHub Apps → New GitHub App**

| Field | Value |
|-------|--------|
| Name | e.g. `Conductor Automation` |
| Homepage URL | Your repository or docs URL |
| Webhook | **Inactive** (spec-PR merge uses org required workflows, not webhooks) |

### Repository permissions

| Permission | Access |
|------------|--------|
| Actions | Read & write |
| Checks | Read & write |
| Contents | Read & write |
| Issues | Read & write |
| Pull requests | Read & write |
| Variables | Read & write |
| Metadata | Read-only (mandatory) |

**Checks** is required so Spec-to-PR triggers can open a `Conductor Spec-to-PR (…)` Check Run that adk-server completes from agent status. After adding it, **each org must re-accept the installation**.

### Organization permissions

| Permission | Access | Required for |
|------------|--------|--------------|
| **Projects** | **Read & write** | `github_project_agent` / `gh project` board tools |

Without **Organization → Projects**, `gh project list` returns 0 boards and
`gh project view` fails with "Could not resolve to a ProjectV2". After adding
this permission, **each org must re-accept the installation** (Install App →
configure → Accept new permissions).

### Subscribe to events

None required for spec-to-PR (workflows listen to `pull_request` in consumer repos). Subscribe to other events only if a future feature needs them.

### Where can this GitHub App be installed?

Choose **Any account** so the App can be installed on `your-org` and any other orgs listed in `ALLOWED_GITHUB_ORGS`.

## 2. Note credentials

1. Copy the numeric **App ID** → `CONDUCTOR_GITHUB_APP_ID`
2. **Generate a private key** (downloads a `.pem` once) → `CONDUCTOR_GITHUB_APP_PRIVATE_KEY`

## 3. Install the App (once per org)

From the App's public page: **Install App → select org → All repositories**.

Repeat for each org listed above. This is the only recurring human step per org, not per repo.

## 4. Store secrets

### GitHub Actions (if you add caller workflows in your org)

This repository does not ship workflow YAML. GitHub rejects Actions secret names that start with `GITHUB_` (reserved prefix). Use
`CONDUCTOR_GITHUB_APP_*` below — the same names work in Supabase Edge Functions and local `.env`. `GITHUB_APP_ID` and `GITHUB_APP_PRIVATE_KEY` are accepted in both places. `GITHUB_APP_CLIENT_ID` is accepted as another name for the app id.

**Settings → Secrets and variables → Actions → Secrets:**

| Secret | Purpose |
|--------|---------|
| `CONDUCTOR_GITHUB_APP_ID` | App ID from step 2 |
| `CONDUCTOR_GITHUB_APP_PRIVATE_KEY` | Full PEM private key |
| `PRIVATE_SSH_KEY` | SSH private key for `git@github.com` clone/fork in hub workflows |
| `PUBLIC_SSH_KEY` | SSH public key matching `PRIVATE_SSH_KEY` |

If you add caller workflows, mint short-lived installation tokens via `actions/create-github-app-token@v2` and configure SSH via `scripts/ci/prepare_ssh_key.py` before clone steps. Python agents mint tokens on demand via `src/github_app` (`github_app.get_token_for_repo("owner/repo")`).

### Consumer org Actions secrets

Each org that runs issue-to-PR, spec-to-PR, or other Conductor caller workflows that mint App tokens needs the same credentials under the same names:

| Secret | Purpose |
|--------|---------|
| `CONDUCTOR_GITHUB_APP_ID` | Same App ID |
| `CONDUCTOR_GITHUB_APP_PRIVATE_KEY` | Same App private key PEM |

This repository does not ship GitHub Actions caller workflows. Add those in your own org if you want label or pull-request automation.

### Runtime secrets

Put `CONDUCTOR_GITHUB_APP_ID` and `CONDUCTOR_GITHUB_APP_PRIVATE_KEY` in the environment of every process that calls GitHub (`.env` for local Docker Compose, your secret manager in any other host). Git operations use short-lived installation tokens from that App. Do not commit the private key.

### Supabase Edge Functions

Set `CONDUCTOR_GITHUB_APP_ID` and `CONDUCTOR_GITHUB_APP_PRIVATE_KEY` on each sync function (replaces `GH_TOKEN`). Shared logic lives in `supabase/functions/_shared/github-app-auth.ts`.

## 5. Verify

```bash
uv run python scripts/setup/verify_github_app.py --repo your-org/conductor
```

Expected output: JWT minted, installation token minted, verification succeeded;
a project probe lists boards (or reports missing `organization_projects` permission).

### Concurrent multi-user model

`gh project` uses the same per-org **installation token** as other `git`/`gh`
commands. Tokens are cached and refreshed under a lock in
`code_executor/github_app_auth.py`, so concurrent Slack users share one App
identity per org — that is the scalable path.

Do **not** use a shared personal PAT (`GITHUB_PROJECT_ACCESS_TOKEN`) in
production: it is a single identity, single rate-limit budget, and only applies
when the App is not configured (local/dev).

## 6. Decommission legacy credentials (after production verification)

Remove from Actions secrets, your secret manager, and Supabase env:

- `GH_TOKEN` / `CORE_GITHUB_TOKEN` / `GITHUB_TOKEN` (static PAT)

Revoke the underlying PAT at the source. **Keep** `PRIVATE_SSH_KEY` / `PUBLIC_SSH_KEY`
for git-over-SSH until all clone paths use HTTPS + App tokens.

## Architecture reference

| Component | Auth mechanism |
|-----------|----------------|
| `src/github_app/auth.py` | JWT + installation tokens (Python, all agents/scripts) |
| Mounted deploy key (`/home/appuser/.ssh/id_ed25519`) | Git-over-SSH in code-executor (optional) |
| `PRIVATE_SSH_KEY` / `PUBLIC_SSH_KEY` Actions secrets | Git-over-SSH in CI via `scripts/ci/prepare_ssh_key.py` (optional) |
| Supabase sync functions | `github-app-auth.ts` (Deno) |
