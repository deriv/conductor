---
name: new-agent-guide
description: Step-by-step guide for creating a new ADK agent or modifying an existing one in this repo. Covers package layout, factory usage, tool bundles, prompt schema, callbacks, settings, and git workflow. Use when scaffolding a new agent package, adding a new tool, changing agent prompt logic, modifying callbacks, or wiring a new bundle.
---

# New Agent Guide

All agents in this repo are built through one shared factory. The full reference for patterns is in [REFERENCE.md](REFERENCE.md).

## Package layout

Every agent is a top-level Python package that looks like this:

```
my_agent/
├── agent.py              # factory call → exports root_agent
├── prompts/
│   ├── agent_prompt.yaml # name / description / instruction
│   ├── schemas.py        # AgentPrompt pydantic model
│   └── load_prompt.py    # loads yaml, returns AgentPrompt
├── tools/
│   └── tool_manager.py   # get_agent_tools() → list
└── callbacks/            # optional; only for non-standard callbacks
    └── error_handling.py
```

Import settings, logging and shared helpers directly from `src` — don't add
per-agent `config/`, `logging/` or `utils/` re-export packages.

## Step 1 — agent.py (always the same shape)

```python
"""My agent."""

from pathlib import Path

from src import telemetry  # noqa: F401  # isort: skip  ← MUST be first import

from src.agents.factory import (
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.config.settings import settings
from src.logging import setup_logger

from .prompts.load_prompt import load_my_agent_prompt
from .tools.tool_manager import get_agent_tools

logger = setup_logger()


def _build_instruction(base_instruction: str) -> str:
    """Inject runtime config into the prompt template."""
    return base_instruction.format(
        github_org=settings.GITHUB_ORG,
        github_username=settings.GITHUB_USERNAME,
    )


root_agent = create_standard_agent(
    StandardAgentDefinition(
        package_dir=Path(__file__).parent,
        prompt_file="agent_prompt.yaml",
        prompt_loader=load_my_agent_prompt,
        tool_provider=get_agent_tools,
        model_config=switchable_anthropic_agent_model_config(
            model=settings.MY_AGENT_MODEL,
            temperature=settings.MY_AGENT_TEMPERATURE,
            extra_headers=settings.MY_AGENT_EXTRA_HEADERS,
        ),
        # Standard callbacks — provide all three fields. Session workspace binding
        # happens automatically via ``make_handle_mcp_errors`` (and the global
        # ``SessionWorkspacePlugin`` on Runner-based entrypoints). Custom
        # ``before_tool_callback`` chains must call
        # ``bind_session_workspace_if_unbound`` at the start.
        domain_hints="file paths, branch names",
        max_context_tokens=settings.MAX_CONTEXT_TOKENS,
        max_token_length=settings.MAX_TOKEN_LENGTH,
        instruction_builder=_build_instruction,
        # Optional extras:
        startup_hooks=(validate_adk_url_security,),   # remove if not needed
        git_user_config=(settings.GITHUB_USERNAME, settings.GIT_USER_EMAIL),  # write agents only
        initialization_message="Initializing My Agent...",
        configuration_message="Configuring My Agent...",
        config_logs=(
            ("Agent Model", settings.MY_AGENT_MODEL),
        ),
        log_tool_count=True,
        success_message="My Agent initialized successfully.",
    ),
    logger=logger,
)
```

Key rules:
- `from src import telemetry` must come before all other project imports.
- `root_agent` is the only exported symbol. Never rename it.
- Choose **one** callback style — `domain_hints`/`max_context_tokens`/`max_token_length` (standard), `callback_config=`, or `callbacks=`. Mixing raises an error.
- `git_user_config` is only needed for write-style agents that interact with local git state.

## Step 2 — prompt YAML

```yaml
# my_agent/prompts/agent_prompt.yaml
agent_name: my-agent
agent_description: "One-line description shown to orchestrators."
agent_instruction: |
  You are a helpful agent for {github_org}.
  GitHub username: {github_username}
  ...
```

Placeholders in `agent_instruction` are filled by `_build_instruction`. Unused placeholders cause a `KeyError` at startup.

## Step 3 — prompt loader (always the same 3 lines)

```python
# my_agent/prompts/load_prompt.py
from pathlib import Path
from src.utils.yaml import load_yaml
from .schemas import AgentPrompt

def load_my_agent_prompt(file_path: Path) -> AgentPrompt:
    return AgentPrompt(**load_yaml(file_path))
```

`schemas.py` is usually identical across agents — copy it:

```python
from pydantic import BaseModel

class AgentPrompt(BaseModel):
    agent_name: str
    agent_description: str
    agent_instruction: str
```

## Step 4 — tool_manager.py

Compose using the bundle helpers from `src/tools/bundles.py`:

```python
# my_agent/tools/tool_manager.py
import src.tools.github_write_allowed_paths as github_tools
import src.tools.file_system_allowed_paths as filesystem_tools
from src.tools.bundles import (
    github_write_bundle, filesystem_write_bundle,
    documentation_bundle, agent_utilities_bundle, combine_tool_bundles,
)
from src.tools.command_line_allowed_paths import create_run_command_with_pr_redirect
from src.tools.rag_gorules import search_gorules_documentation  # swap for your domain
from src.logging import setup_logger

logger = setup_logger()
run_command = create_run_command_with_pr_redirect(
    github_tools.create_pull_request,
    github_tools.update_pull_request_description,
)


def get_agent_tools() -> list:
    return combine_tool_bundles(
        github_write_bundle(),            # clone/branch/push/PR
        filesystem_write_bundle(),        # read/write/edit/delete
        [run_command],                    # raw extras as a plain list
        documentation_bundle(search_gorules_documentation),
        agent_utilities_bundle(),
    )
```

Available bundles (see [REFERENCE.md](REFERENCE.md) for override options):

| Bundle | Use for |
|--------|---------|
| `github_write_bundle()` | Write-style agents (clone → branch → push → PR) |
| `github_review_bundle(tool_namespace=...)` | Reviewer agents (PR fetch → checkout → review) |
| `filesystem_write_bundle()` | Read + write filesystem access |
| `filesystem_readonly_bundle()` | Read-only filesystem access |
| `documentation_bundle(search_fn)` | Domain-specific RAG search |
| `agent_utilities_bundle()` | ClickUp task lookup + Slack chart generation (almost every agent) |
| `combine_tool_bundles(...)` | Flatten all bundles + raw lists |

Override a single tool inside a bundle (keep everything else canonical):

```python
github_write_bundle(clone_repository=my_custom_clone)
filesystem_write_bundle(tool_namespace=my_agent_filesystem_tools)
```

## Step 5 — settings

Add your agent's settings keys to `src/config/settings.py`:

```python
# Pydantic settings: each field is overridable by an env var of the same name.
# Model names are LiteLLM proxy aliases (e.g. "code-junkie").
MY_AGENT_MODEL: str = "code-junkie"
MY_AGENT_TEMPERATURE: float = 0.3
MY_AGENT_EXTRA_HEADERS: dict[str, Any] = {}
```

## Step 6 — register the agent

A top-level package with an `agent.py` exposing `root_agent` is discovered by `adk web` automatically. Wire it into the rest of the platform at these registration points:

1. **Agent metadata** — add an `AgentInfo` entry to `AGENT_REGISTRY` in `src/config/agent_registry.py` (description, routing hint, `auth_name`, `read_only`, Slack tile text). The orchestrator's team roster, the proactive classifier, `AGENT_NAME_MAP` and the default read-only agent list are all derived from it.
2. **Slack orchestrator delegation** — add `(adk_name, "package.agent", "root_agent")` to `_SPECIALIST_LOADERS` in `slack_orchestrator/specialists.py` (lazy stub loaded on first transfer). Keep `_default_orchestrator_specialist_modules()` in `src/config/settings.py` (the `ORCHESTRATOR_SPECIALIST_MODULES` default) in step with it — it mirrors the same catalog.
3. **Cron / programmatic runs** (optional) — add `agent_id → "package.agent:root_agent"` to `CRON_AGENT_MODULES` and the package prefix to `CRON_ALLOWED_MODULE_PREFIXES` in `src/config/settings.py`. Use the same `agent_id` as `AGENT_REGISTRY` (add a second key only when a CI poller still uses a historical alias). `tests/test_cron_deployment_config_consistency.py` checks the settings defaults, and `.env.example` when both vars are set there.
4. **HTTP auth** (if exposed on its own path) — add a rule to `_default_path_auth_configs()` in `src/config/settings.py`.

## Decision tree

```
Need to write to GitHub? → git_user_config + github_write_bundle()
Read-only PR review?     → github_review_bundle() + filesystem_readonly_bundle()
Sub-agents / workflow?   → agent_kwargs={"sub_agents": [...]}
Bespoke sub-agent (Agent(...) not via factory)? → manually wire get_pdf_image + load_artifact_references (see REFERENCE.md)
Custom callbacks?        → callbacks=StandardAgentCallbacks(before_tool_callback=..., before_model_callback=...)
Docs injection at boot?  → _build_instruction loads markdown, formats into base_instruction
```

## Additional resources

- [REFERENCE.md](REFERENCE.md) — full bundle API, callback details, shared utilities
