# Contributing to Conductor

Thank you for your interest in contributing to Conductor! This document explains how to get involved.

## Code of Conduct

Please read and follow our [Code of Conduct](CODE_OF_CONDUCT.md). We are committed to providing a welcoming and inclusive environment.

## Ways to Contribute

- **Report bugs** — open an issue
- **Request features** — open an issue
- **Fix bugs / implement features** — submit a pull request
- **Improve documentation** — typos, clarity, missing sections
- **Share integrations** — show how you connected a new low-code tool or agent

New to the codebase? Read [docs/DEVELOPER_GUIDE.md](docs/DEVELOPER_GUIDE.md) before your first change. It maps the packages, the ADK web and Slack paths, and how configuration is loaded.

## Getting Started

### Prerequisites

- Python 3.13 (see `.python-version`) and [uv](https://github.com/astral-sh/uv)
- Docker Compose or Podman + podman-compose (to run the full stack)
- An OpenAI-compatible LiteLLM proxy, a GitHub App, and a Supabase project — see the [README](README.md#setup)
- A Slack app (Socket Mode) when you want the Slack interface — [docs/slackbot/SLACK_SETUP.md](docs/slackbot/SLACK_SETUP.md)

### Local Setup

```bash
git clone https://github.com/deriv-com/conductor.git
cd conductor
uv sync
cp .env.example .env
cp code_executor/.env.example code_executor/.env
cp slack_app/.env.slackapp.example slack_app/.env.slackapp
# Fill in your credentials (see README "Configure environment files")
```

ADK web (local UI):

```bash
ADK_WEB_DEV_AUTH=true uv run adk web --session_service_uri=patched-sqlite:// --memory_service_uri=memory://
```

Slack (create the app first — [docs/slackbot/SLACK_SETUP.md](docs/slackbot/SLACK_SETUP.md)):

```bash
make slack-bot                     # Podman: code-executor, adk-server, openclaw-browser, slack-bot
docker compose up --build adk-server slack-bot code-executor openclaw-browser
uv run python adk_server.py        # API the Slack bot calls
uv run python -m slack_app.app     # Slack bot
```

Both interfaces together, and the shell or browser services, are in the [README](README.md#5-set-up-adk-web). ADK web and `adk_server.py` both default to port 8000; give ADK web `--port 8080` when the Slack server is already on 8000.

Run the test suite:

```bash
make test        # uv run python -m pytest ./tests
```

For changes to startup, tools, or model integration, also run the
[runtime and live-agent checks](README.md#verification). Unit tests alone do not
verify model/provider compatibility or container startup. Keep live credentials
in ignored environment files and exclude private data from test reports.

## Pull Request Process

1. **Fork** the repository and create your branch from `master`:
   ```bash
   git checkout -b feat/my-feature
   ```

2. **Write tests** for any new behaviour. Run `make test` locally before opening a PR.

3. **Run the pre-commit hooks** (ruff, ruff-format, bandit) before committing:
   ```bash
   uvx pre-commit run -a     # or `make pre-flight` if pre-commit is installed
   ```

4. **Keep commits focused.** One logical change per commit.

5. **Open a PR** against `master` with a clear description:
   - What problem does this solve?
   - How did you test it?
   - Any breaking changes?

6. **Respond to review feedback** within a reasonable timeframe.

PRs are squash-merged after approval.

## Adding a New Agent

Each agent lives in its own top-level directory. The minimal structure is:

```
my_agent/
  __init__.py
  agent.py          # defines root_agent (an ADK Agent)
  prompts/
    agent_prompt.yaml
  tools/
    tool_manager.py
```

After creating the agent (its `agent.py` must expose `root_agent`):

1. Register it in `src/config/agent_registry.py` (add an `AgentInfo` entry to `AGENT_REGISTRY`).
2. Add its lazy loader to `_SPECIALIST_LOADERS` in `slack_orchestrator/specialists.py` and the matching entry to `_default_orchestrator_specialist_modules()` in `src/config/settings.py`.
3. If it has its own HTTP path, add it to `_default_path_auth_configs()` in `src/config/settings.py`.
4. Add any agent-specific settings (e.g. `MY_AGENT_MODEL`) to `src/config/settings.py`.
5. Write tests in `tests/`.

The orchestrator's team roster is rendered from the registry, so no manual prompt edits are needed for routing.

See the [New Agent Guide](.agents/skills/new-agent-guide/SKILL.md) for detailed instructions.

## Reporting Security Issues

**Do not open a public issue for security vulnerabilities.** See [SECURITY.md](SECURITY.md) for the responsible disclosure process.

## Commit Message Style

We follow [Conventional Commits](https://www.conventionalcommits.org/):

```
feat: add GoRules hot-reload support
fix: handle empty PR diff in code quality agent
docs: clarify BuildShip webhook setup
chore: upgrade google-adk to 1.4.0
```

## License

By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
