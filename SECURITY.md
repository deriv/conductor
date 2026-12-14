# Security Policy

## Supported Versions

We apply security fixes to the latest release. We encourage you to always run the most recent version.

| Version | Supported |
|---------|-----------|
| latest  | ✅        |
| older   | ❌        |

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues.**

If you discover a security vulnerability, please report it responsibly:

Use **[Report a vulnerability](https://github.com/deriv-com/conductor/security/advisories/new)** on this project's Security page. Reports go privately to the Conductor maintainers; do not create a report on a fork.

If private reporting is unavailable, email `security@deriv.com`, the contact published in [Deriv's security reporting policy](https://deriv.com/terms-and-conditions/bug-bounty-program-terms). Do not include vulnerability details in a public issue. Reporting a Conductor issue does not imply eligibility for a bug bounty.

Please include:
- A description of the vulnerability and its potential impact
- Steps to reproduce (proof-of-concept code if applicable)
- Any suggested remediation

We will acknowledge your report within **48 hours** and aim to release a fix within **14 days** for critical issues. We will credit you in the release notes unless you request otherwise.

## Scope

Security issues we want to know about:

- **Credential exposure** — secrets or tokens leaking via logs, responses, or storage
- **Prompt injection** — adversarial content in Slack messages or external data manipulating agent behaviour
- **Privilege escalation** — bypassing org/write-access guards in agent tools
- **SSRF / code execution** — unintended external requests or code execution via agent inputs
- **Dependency vulnerabilities** — known CVEs in our Python dependencies

Out of scope: social engineering, physical attacks, issues in third-party services (Slack, GitHub, Supabase).

## Security Practices

Conductor implements several layers of defence:

- **ADK API authentication** — every adk-server path except health checks and a few internal endpoints (each of which requires `ADK_INTERNAL_SERVICE_TOKEN`) requires a Cloudflare Access JWT validated against `CF_ACCESS_TEAM_DOMAIN` / `CF_ACCESS_AUDIENCE_TAG` (per-path levels in `PATH_AUTH_CONFIGS`); the Slack bot uses a shared `ADK_INTERNAL_SERVICE_TOKEN` instead
- **Slack user authorization** — built-in email lists (`CONDUCTOR_WRITE_USERS`, `CONDUCTOR_READ_USERS`) or, optionally, Okta groups (`OKTA_DOMAIN`, `OKTA_API_TOKEN`, `OKTA_READ_GROUP`, `OKTA_WRITE_GROUP`), plus `SLACK_AUTH_SECRET_KEY` for signing. **When neither is configured, the bot fails closed**: user requests are refused and only bots in `SLACK_BOTS_USER_ID` are served. There is no allow-everyone mode. A partial Okta configuration, or a missing or placeholder signing key, stops the bot at startup
- **Tool-level authorization** — write-capable tools deny calls that carry no authorization context (`AUTHZ_STRICT_MODE=true`). The local ADK web UI gets write access only through `ADK_WEB_DEV_AUTH=true`, which Compose sets on the `adk-web` service alone. `adk-web` has no authentication of its own: keep it bound to `127.0.0.1` and never expose it through a NodePort, load balancer or public ingress
- **Org allowlist** — agents only act on repositories in `ALLOWED_GITHUB_ORGS`
- **Human confirmation before writes (code-enforced)** — in interactive Slack and ADK web sessions, a `before_tool_callback` refuses these tools until a person confirms:
  - `code_review_agent` and `security_review_agent`: `review_pull_request` and `add_pull_request_comment`
  - `release_automation_agent`: `trigger_github_workflow`

  For these, the newest user message must be a short, plain confirmation ("yes", "approved", "go ahead" …, with no negation, question or caveat) that follows a reply the agent already showed (the draft review or run summary).
  - `issue_to_pr_agent`: branch, file, push and pull-request tools wait for plan approval (OpenSpec planning files under `openspec/changes/<name>/` may be written first). This gate is looser: an approval word anywhere in one of the last few user messages counts, so a request such as "implement #12, go ahead" approves itself.

  Request wording ("without confirmation", "run autonomously") cannot open the review or release gates. Only server-side signals bypass the gates: `ISSUE_TO_PR_CI_MODE` (issue-to-PR), `CODE_REVIEWER_CI_MODE` / `SECURITY_REVIEWER_CI_MODE` or agents built for unattended CI (GitHub Actions runners), the cron runner's `_cron_unattended` session flag (scheduled jobs a person created; reviewers and release only), and, for release workflows only, senders listed in `RELEASE_AUTOMATION_UNATTENDED_SENDER_IDS` (matched against the signed Slack auth identity). These gates check *that* a person confirmed after the draft; it does not compare the posted text with the draft, so a model that changes the content after "yes" is not caught.
- **No bot approvals** — `review_pull_request` posts a requested `APPROVE` as a plain comment unless `REVIEWER_ALLOW_APPROVE=true`, so the reviewers never count toward branch-protection approvals by default. `request-changes` and `comment` are unaffected.
- **Short-lived tokens** — GitHub App installation tokens expire in 1 hour; no static PATs
- **Sandboxed execution** — shell commands run in the separate `code-executor` container with a dedicated workspace; the API and Slack containers run read-only with dropped capabilities
- **Command and environment allow-lists** — agent commands are checked against a per-policy allow-list (`src/utils/command_line_*.py`), and the environment they run in is filtered too (`src/utils/subprocess_env.py`): an allow-listed binary plus `LD_PRELOAD`, `NODE_OPTIONS`, `GIT_CONFIG_*` or `GIT_SSH_COMMAND` would otherwise be arbitrary execution. Variables the *model* chooses are allow-listed; environments our own code assembles from open-ended sources (a cloned repo's `.env` for a Playwright run) are deny-listed instead, so a product's own `DATABASE_URL` or `NEXTAUTH_URL` still reaches its tests. The code-executor applies its own independent deny pass so it does not depend on its caller. Shared git guards (`src/utils/git_command_safety.py`) reject the `git config` keys that make git run a command, the global options that relocate what it executes, and any `push`/`fetch`/`remote`/`clone` URL outside the allow-list — each of which would hand the GitHub App installation token to another host
- **Static analysis** — ruff and Bandit run via pre-commit (`uvx pre-commit run -a` / `make pre-flight`)
- **Release checks** — CI scans Git history for secrets, audits Python/Node dependencies, and exercises real runtime processes and browser execution. Reviewed example values are allow-listed by exact file and value in `.gitleaks.toml`.
- **Private local services** — Compose binds published ports to localhost; the code executor refuses an empty or example authentication secret. Neither ADK web nor the browser API provides user authentication.
