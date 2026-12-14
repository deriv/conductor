# New Agent — Reference

## StandardAgentDefinition fields

| Field | Type | Required | Notes |
|-------|------|----------|-------|
| `package_dir` | `Path` | yes | `Path(__file__).parent` |
| `prompt_file` | `str` | yes | Filename under `prompts/`, e.g. `"agent_prompt.yaml"` |
| `prompt_loader` | `Callable[[Path], PromptDefinition]` | yes | Returns an object with `agent_name`, `agent_description`, `agent_instruction` |
| `tool_provider` | `Callable[[], Sequence]` | yes | Usually `get_agent_tools` |
| `model_config` | `AnthropicFactoryConfig` | yes | Usually from ``switchable_anthropic_agent_model_config(...)``; builds LiteLLM via ``OPENAI_BASE_URL`` |
| `domain_hints` | `str` | one callback style | Comma-separated context hints for the context-length callback, e.g. `"file paths, branch names"` |
| `max_context_tokens` | `int` | one callback style | Use `settings.MAX_CONTEXT_TOKENS` |
| `max_token_length` | `int` | one callback style | Use `settings.MAX_TOKEN_LENGTH` |
| `callback_config` | `StandardAgentCallbackConfig` | one callback style | Explicit config object instead of direct fields |
| `callbacks` | `StandardAgentCallbacks` | one callback style | Fully custom callbacks for outliers |
| `instruction_builder` | `Callable[[str], str] \| None` | no | Transforms raw `agent_instruction` string at startup |
| `startup_hooks` | `tuple[Callable, ...]` | no | Called in order before agent creation, e.g. `(validate_adk_url_security,)` |
| `git_user_config` | `tuple[str\|None, str\|None] \| None` | no | `(username, email)` — write agents only |
| `initialization_message` | `str \| None` | no | Logged before hooks run |
| `configuration_message` | `str \| None` | no | Logged after hooks, before tools |
| `config_logs` | `tuple[tuple[str, Any], ...]` | no | `(("label", value), ...)` key-value log lines |
| `log_tool_count` | `bool` | no | Log total registered tools |
| `success_message` | `str \| None` | no | Logged after `Agent(...)` is created |
| `agent_kwargs` | `dict` | no | Passed through to `Agent(...)`, e.g. `{"sub_agents": [...]}` |
| `include_pdf_image_block` | `bool` | no | Default `True`. Set `False` to omit `get_pdf_image` + the artifact-loader callback for agents that never see Slack PDFs |

## ``switchable_anthropic_agent_model_config`` / ``AnthropicFactoryConfig``

```python
from src.agents.factory import switchable_anthropic_agent_model_config

switchable_anthropic_agent_model_config(
    model=settings.MY_AGENT_MODEL,       # bare ``claude-...`` or legacy ``openai/claude-...``
    temperature=settings.MY_AGENT_TEMPERATURE,
    extra_headers=settings.MY_AGENT_EXTRA_HEADERS,
    max_tokens=None,                    # optional; defaults to ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS
)
```

At ``.build()`` time this calls ``build_anthropic_model``, which always routes through the LiteLLM proxy at ``OPENAI_BASE_URL``.

## Callback styles (mutually exclusive)

### Standard (most agents)

Provide all three fields; the factory builds `StandardAgentCallbacks` for you:

```python
domain_hints="file paths, branch names",
max_context_tokens=settings.MAX_CONTEXT_TOKENS,
max_token_length=settings.MAX_TOKEN_LENGTH,
```

### Reuse another agent's callbacks

```python
from discovery_agent.callbacks.error_handling import handle_mcp_errors
from src.agents.callbacks import StandardAgentCallbacks

callbacks=StandardAgentCallbacks(
    before_tool_callback=handle_mcp_errors,
),
```

## Bundle API

### github_write_bundle

Default tools (in order): `add_upstream_remote_and_pull`, `clone_repository`, `create_branch`, `push_files`, `fork_repository`, `create_pull_request`

```python
github_write_bundle(
    tool_namespace=github_write_tools,     # default: src.tools.github_write_allowed_paths
    clone_repository=my_clone,             # override individual tools
    include_upstream_sync=True,            # set False to drop add_upstream_remote_and_pull
    include_clone=True,
    include_fork=True,
    extras=[extra_tool],                   # append after canonical set
)
```

### github_review_bundle

Default tools: `get_pull_request_info`, `get_pull_request_files`, `get_pull_request_diff`, `get_pull_request_comments`, `add_pull_request_comment`, `review_pull_request`, `checkout_pull_request`, `clone_repository`, `cleanup_repository`

```python
github_review_bundle(
    tool_namespace=my_review_tools,   # required — no shared default for reviewers
    extras=[check_vulnerabilities],
)
```

### filesystem_write_bundle

Default tools: `read_text_file`, `search_files`, `write_file`, `edit_file`, `create_directory`, `move_file`, `delete_file`, `directory_tree`

```python
filesystem_write_bundle(
    tool_namespace=filesystem_tools,   # default: src.tools.file_system_allowed_paths
    write_file=my_write_file,          # override individual tools
    extras=[],
)
```

### filesystem_readonly_bundle

Default tools: `read_text_file`, `search_files`, `read_media_file`, `get_file_info`, `list_directory_with_sizes`, `directory_tree`

```python
filesystem_readonly_bundle(
    tool_namespace=strict_review_tools,  # default: src.tools.file_system_review_strict
    extras=[],
)
```

### documentation_bundle

```python
documentation_bundle(search_fn)         # wraps a single search tool in a list
```

Pick the right RAG module:

| Domain | Import |
|--------|--------|
| GoRules | `from src.tools.rag_gorules import search_gorules_documentation` |
| Zuplo | `from src.tools.rag_zuplo import search_zuplo_documentation` |
| Buildship | `from src.tools.rag_buildship import search_buildship_documentation` |
| Custom | Implement in `my_agent/tools/rag.py` using `src.tools.rag_common` |

### agent_utilities_bundle

```python
agent_utilities_bundle()    # returns [fetch_clickup_task_description, generate_and_send_chart]
```

### combine_tool_bundles

Accepts any mix of lists and bundle results. Flattens and deduplicates.

```python
combine_tool_bundles(
    github_write_bundle(),
    filesystem_write_bundle(),
    [run_command, custom_tool],
    documentation_bundle(search_fn),
    agent_utilities_bundle(),
)
```

## Shared utilities

| Utility | Import |
|---------|--------|
| Load YAML | `from src.utils.yaml import load_yaml` |
| Load markdown files | `from src.utils.markdown import get_all_markdown_files, load_markdown_files` |
| Load single markdown file | `from src.utils.markdown import load_single_document` |
| GitHub URL helpers | `from src.utils.github import validate_github_organization, convert_https_to_ssh` |
| Logger | `from src.logging import setup_logger` |
| Settings | `from src.config.settings import settings` |

## run_command wiring

For write agents that need a CLI tool with PR redirect support:

```python
import src.tools.github_write_allowed_paths as github_tools
from src.tools.command_line_allowed_paths import create_run_command_with_pr_redirect

run_command = create_run_command_with_pr_redirect(
    github_tools.create_pull_request,
    github_tools.update_pull_request_description,
)
```

For agents that only need `/tmp`-scoped command execution (api_builder style):

```python
from src.tools.command_line_tmp_only import run_command
```

For read-only/reviewer agents (strict allowlist):

```python
from src.tools.command_line_strict import run_command
```

## What stays local to each agent

- `prompts/agent_prompt.yaml` — domain-specific name, description, instruction
- `prompts/load_prompt.py` — domain-specific loader (usually just `AgentPrompt(**load_yaml(path))`)
- `tools/tool_manager.py` — tool composition for this agent
- Domain-specific tool modules (zen engine validators, node generators, schema validators, etc.)
- `_build_instruction` in `agent.py` — domain-specific prompt formatting

## What is intentionally NOT local

Do not create local copies of:
- `utils/output_validator.py` → use `src.utils.output_validator`
- `utils/github.py` → use `src.utils.github`
- `utils/markdown.py` → use `src.utils.markdown`
- `utils/yaml.py` → use `src.utils.yaml`
- `tools/file_system.py` → use the relevant `src/tools/file_system_*.py`
- `tools/command_line.py` → use the relevant `src/tools/command_line_*.py`
- `tools/rag.py` → use the relevant `src/tools/rag_*.py`
- `telemetry.py` → `from src import telemetry`
- `config/settings.py` or `logging/logger.py` → import directly from `src`

## Orchestrator / sub-agent pattern

```python
# my_agent/sequential_workflow.py (or similar)
from google.adk.agents import Agent
from src.agents.factory import switchable_anthropic_agent_model_config

sequential_workflow_agent = Agent(
    name="my-workflow-agent",
    ...
)

# my_agent/agent.py
from .sequential_workflow import sequential_workflow_agent

root_agent = create_standard_agent(
    StandardAgentDefinition(
        ...
        agent_kwargs={"sub_agents": [sequential_workflow_agent]},
    ),
    logger=logger,
)
```

**Bespoke sub-agents do not inherit tools or callbacks.** A hand-built
`Agent(...)` / `LlmAgent(...)` wired via `agent_kwargs={"sub_agents": [...]}`
(native ADK transfer) shares conversation contents with its parent, but **not**
tools or `before_model_callback`. If that node may handle a turn where a
Slack-uploaded PDF is in play, add both manually:

```python
from src.adk.artifact_loader import load_artifact_references
from src.agents.factory import PDF_IMAGE_BLOCK
from src.tools.staged_pdf_image_reader import get_pdf_image

sub_agent = LlmAgent(
    ...,
    instruction=base_instruction + PDF_IMAGE_BLOCK,
    tools=[..., get_pdf_image],
    before_model_callback=[existing_callback, load_artifact_references],
)
```

(`AgentTool(agent=X)` specialists are different — they are isolated
sub-invocations and generally do not see the parent's raw conversation, so
they usually do not need this wiring.)
