import os
from pathlib import Path

from . import telemetry  # noqa: F401 # isort: skip

from google.adk.agents import LlmAgent

from src.tools.async_offload import offload_sync_tool
from src.utils.ci_shell_routing import apply_ci_shell_routing

apply_ci_shell_routing()

from discovery_agent.prompts import load_discovery_agent_prompt
from src.adk.handback import HANDBACK_PROMPT_TEMPLATE
from src.agents.factory import (
    AGENT_HTML_BLOCK,
    CURRENT_DATE_TOOL_BLOCK,
    LARGE_FILE_BLOCK,
    PDF_IMAGE_BLOCK,
    switchable_anthropic_agent_model_config,
)
from src.agents.long_term_memory import (
    inject_memory_instruction,
    inject_memory_tools,
    wrap_memory_after_agent_callback,
    wrap_memory_before_agent_callback,
)
from src.config.settings import settings

from .callbacks.artifact_management import (
    load_screenshot_artifacts,
    save_screenshot_artifact,
)
from .callbacks.browser_session_cleanup import cleanup_browser_session
from .callbacks.ci_handoff import return_analysis_to_ci_parent
from .callbacks.context_compression import handle_context_length
from .callbacks.cost_tracking import track_session_cost_after_model
from .callbacks.credential_memory import (
    extract_and_save_credentials,
    inject_credentials_into_context,
)
from .callbacks.error_handling import handle_mcp_errors
from .sub_agents.product_analyst import product_analyst_agent
from .tools.tool_manager import (
    PROFILE_CI_EXPLORE,
    PROFILE_CI_VERIFY,
    PROFILE_FULL,
    get_agent_tools,
)

agent_model = settings.WEB_QUALITY_AUTOMATION_ENGINEER_MODEL
agent_temp = settings.WEB_QUALITY_AUTOMATION_ENGINEER_TEMPERATURE
agent_extra_headers = settings.WEB_QUALITY_AUTOMATION_ENGINEER_EXTRA_HEADERS
agent_max_retries = settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES

_CI_MODE_INSTRUCTION = """
## CI MODE — AUTOMATED WEB-QUALITY CHECK (GitHub Actions) (MANDATORY)

`WEB_QUALITY_CI_MODE` is active. You are running in a GitHub Actions workflow, not Slack.

NON-NEGOTIABLE rules:
- Plan approval is PRE-AUTHORIZED. State a brief inline plan (2-5 bullets), then
  immediately continue with tool calls — do NOT wait for user approval and do NOT
  end the turn after the plan.
- Follow your standard instructions for filing bug reports, generating Playwright
  tests, and auto-fixing confirmed bugs where applicable.
- End your turn with a concise findings report (what was checked, what was found,
  any bug reports/PRs filed with links).
- Do not explain how to enable this workflow; this run is already automated.
- If the run prompt says VERIFY mode, load the `web-quality-verify` skill and follow
  it — that run verifies one spec-driven change against a deployed preview. File
  GitHub issues only for confirmed bugs outside the spec scope, in the input repo
  named in the prompt (not the default fix repo). Implementation mismatches go
  only to the implementation PR as REQUEST_CHANGES via the SPEC-MATCH /
  FEATURE-IMPLEMENTED trailers. Also load
  `feature-verification` and run checkpoint 2 (feature-verify); load
  `usability-review` for the in-scope usability pass; load
  `ui-standards-audit` (and focused `ui-*` as needed) for visual/design
  defects. `web-quality-verify`
  owns filing and the SPEC-MATCH / FEATURE-IMPLEMENTED trailers.

---
"""


def _is_ci_mode() -> bool:
    return os.getenv("WEB_QUALITY_CI_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


# Load core prompt
prompt_file_path = Path("discovery_agent/prompts/core.yaml")
agent_prompt = load_discovery_agent_prompt(prompt_file_path)

agent_name = agent_prompt.agent_name
agent_description = agent_prompt.agent_description

_auto_fix_allowed_display = (
    settings.DISCOVERY_AUTO_FIX_ALLOWED_REPOS.strip()
    if settings.DISCOVERY_AUTO_FIX_ALLOWED_REPOS.strip()
    else "(any repo)"
)

_core_agent_instruction = (
    agent_prompt.agent_instruction.replace(
        "{GITHUB_USERNAME}", settings.GITHUB_USERNAME
    )
    .replace(
        "{QUALITY_AUTOMATION_REPO}",
        settings.QUALITY_AUTOMATION_REPO,
    )
    .replace("{MOBILE_APP_REPO}", settings.MOBILE_APP_REPO)
    .replace(
        "{MOBILE_TOOL_ANDROID_APP}",
        settings.MOBILE_TOOL_ANDROID_APP,
    )
    .replace(
        "{MOBILE_TOOL_IOS_APP}",
        settings.MOBILE_TOOL_IOS_APP,
    )
    .replace("{SECONDARY_APP_REPO}", settings.SECONDARY_APP_REPO)
    .replace(
        "{MOBILE_TOOL_SECONDARY_ANDROID_APP}",
        settings.MOBILE_TOOL_SECONDARY_ANDROID_APP,
    )
    .replace(
        "{MOBILE_TOOL_SECONDARY_IOS_APP}",
        settings.MOBILE_TOOL_SECONDARY_IOS_APP,
    )
    .replace(
        "{MOBILE_TOOL_SECONDARY_UPLOAD_VALID}",
        settings.MOBILE_TOOL_SECONDARY_UPLOAD_VALID,
    )
    .replace(
        "{MOBILE_TOOL_SECONDARY_UPLOAD_INVALID}",
        settings.MOBILE_TOOL_SECONDARY_UPLOAD_INVALID,
    )
    .replace(
        "{DISCOVERY_STAGING_BASE_URL}",
        settings.DISCOVERY_STAGING_BASE_URL or "(not set)",
    )
    .replace(
        "{DISCOVERY_PRODUCTION_BASE_URL}",
        settings.DISCOVERY_PRODUCTION_BASE_URL or "(not set)",
    )
    .replace("{DISCOVERY_BUG_REPORT_REPO}", settings.DISCOVERY_BUG_REPORT_REPO)
    .replace("{DISCOVERY_APP_FIX_REPO}", settings.DISCOVERY_APP_FIX_REPO)
    .replace(
        "{DISCOVERY_AUTO_FIX_ENABLED}",
        "true" if settings.DISCOVERY_AUTO_FIX_ENABLED else "false",
    )
    .replace(
        "{DISCOVERY_AUTO_FIX_ALLOWED_REPOS}",
        _auto_fix_allowed_display,
    )
    .replace(
        "{DISCOVERY_AUTO_FIX_HUB_REPO}",
        settings.DISCOVERY_AUTO_FIX_HUB_REPO,
    )
    .replace(
        "{DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS}",
        settings.DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS
        or "(none — Actions tools blocked)",
    )
    .replace(
        "{WEB_QUALITY_CHECK_SHARED_WORKFLOW_DOC_URL}",
        settings.WEB_QUALITY_CHECK_SHARED_WORKFLOW_DOC_URL,
    )
    .replace(
        "{CI_MODE_BLOCK}",
        _CI_MODE_INSTRUCTION if _is_ci_mode() else "",
    )
)
_base_agent_instruction = (
    _core_agent_instruction
    + "\n\n"
    + LARGE_FILE_BLOCK
    + "\n\n"
    + PDF_IMAGE_BLOCK
    + "\n\n"
    + AGENT_HTML_BLOCK
    + "\n\n"
    + CURRENT_DATE_TOOL_BLOCK
    + "\n\n"
    + HANDBACK_PROMPT_TEMPLATE.format(parent_name="engineer_manager")
)
agent_instruction = inject_memory_instruction(_base_agent_instruction)


def build_agent(*, profile: str = PROFILE_FULL) -> LlmAgent:
    """Build the interactive agent or a reduced single-purpose CI profile."""
    if profile not in {PROFILE_FULL, PROFILE_CI_EXPLORE, PROFILE_CI_VERIFY}:
        raise ValueError(f"Unknown discovery agent profile: {profile}")
    interactive = profile == PROFILE_FULL
    _lazy_tools = (
        "\nSpecialist tools (mobile, TestMu) are deferred. If a skill or "
        "task needs an absent tool, call enable_discovery_capabilities, then "
        "continue on the next turn.\n"
    )
    instruction = (
        agent_instruction + _lazy_tools
        if interactive
        else _core_agent_instruction
        + "\n\n"
        + CURRENT_DATE_TOOL_BLOCK
        + "\nSpecialist tools are deferred. If a skill or task needs an absent tool, "
        "call enable_discovery_capabilities, then continue on the next turn. "
        "Read full tool-evidence artifacts with read_text_file using small line ranges; "
        "the inline index is not the complete evidence. "
        "After delegated analytics returns, use its report and continue this QA task."
    )
    tools = get_agent_tools(profile=profile)
    analyst = product_analyst_agent.clone()
    if not interactive:
        analyst.instruction += (
            "\nCI completion: your report is intermediate evidence for Discovery. "
            "The runtime returns control to it after your report; no user follow-up is needed."
        )
        analyst.after_model_callback = [
            *analyst.after_model_callback,
            return_analysis_to_ci_parent,
        ]
    return LlmAgent(
        model=switchable_anthropic_agent_model_config(
            model=agent_model,
            temperature=agent_temp,
            extra_headers=agent_extra_headers,
            # Same window as Slack: summarization (not a smaller cap) bounds cost.
            max_tokens=128_000,
            max_retries=agent_max_retries,
            thinking_budget_tokens=(
                settings.THINKING_BUDGET_TOKENS
                if settings.THINKING_MODE_ENABLED
                and settings.THINKING_ANTHROPIC_DISCOVERY_ENABLED
                else None
            ),
        ).build(),
        name=agent_name,
        instruction=instruction,
        tools=[
            offload_sync_tool(t)
            for t in (inject_memory_tools(tools) if interactive else tools)
        ],
        sub_agents=[analyst],
        disallow_transfer_to_peers=True,
        before_tool_callback=handle_mcp_errors,
        after_tool_callback=save_screenshot_artifact,
        before_model_callback=[
            inject_credentials_into_context,
            load_screenshot_artifacts,
            handle_context_length,
        ],
        after_model_callback=[
            extract_and_save_credentials,
            track_session_cost_after_model,
        ],
        before_agent_callback=(
            wrap_memory_before_agent_callback(None) if interactive else None
        ),
        after_agent_callback=(
            wrap_memory_after_agent_callback(cleanup_browser_session)
            if interactive
            else cleanup_browser_session
        ),
    )


def build_ci_explore_agent(*, unattended_ci: bool = True) -> LlmAgent:
    del unattended_ci
    return build_agent(profile=PROFILE_CI_EXPLORE)


def build_ci_verify_agent(*, unattended_ci: bool = True) -> LlmAgent:
    del unattended_ci
    return build_agent(profile=PROFILE_CI_VERIFY)


agent = build_agent()

root_agent = agent
