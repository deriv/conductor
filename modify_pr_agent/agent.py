"""Modify PR agent — Issue-to-PR OpenSpec journey on an existing PR."""

from pathlib import Path

from src import telemetry  # noqa: F401 # isort: skip

from discovery_agent.callbacks.artifact_management import save_screenshot_artifact
from discovery_agent.callbacks.browser_session_cleanup import cleanup_browser_session
from discovery_agent.callbacks.credential_memory import (
    extract_and_save_credentials,
    inject_credentials_into_context,
)
from src.agents.factory import (
    SPEC_HTML_BLOCK,
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.logging import get_logger
from src.utils.spec_ci_unattended import (
    MODIFY_PR_CI_TOOL_KWARGS,
    merge_tool_kwargs,
    spec_factory_kwargs,
)

from .config.settings import settings
from .config.validation import validate_adk_url_security
from .prompts.load_prompt import load_modify_pr_agent_prompt
from .tools.tool_manager import get_agent_tools

logger = get_logger(__name__)


def _build_instruction(base_instruction: str) -> str:
    """Inject runtime config into the prompt template."""
    return base_instruction.format(
        github_org=settings.GITHUB_ORG,
        github_username=settings.GITHUB_USERNAME,
        default_repo=settings.SPEC_CODER_DEFAULT_REPO,
        default_framework=settings.SPEC_CODER_DEFAULT_FRAMEWORK,
        coverage_threshold=settings.SPEC_CODER_COVERAGE_THRESHOLD,
        design_system_packages=", ".join(settings.SPEC_CODER_DESIGN_SYSTEM_PACKAGES),
        core_openapi_url=settings.SPEC_CODER_CORE_OPENAPI_URL,
    )


def build_agent(*, unattended_ci: bool = False):
    """Build Modify PR agent. Queue jobs use ``unattended_ci=True`` (CI-lean tools)."""
    tool_kwargs = merge_tool_kwargs(unattended_ci, MODIFY_PR_CI_TOOL_KWARGS)
    factory_kwargs = spec_factory_kwargs(
        unattended_ci,
        {
            "include_mermaid_usage_block": True,
            "include_posthog_tools_block": settings.SPEC_CODER_INCLUDE_POSTHOG,
            "include_html_block": True,
            "html_block": SPEC_HTML_BLOCK,
        },
    )
    profile = "unattended CI" if unattended_ci else "interactive"
    return create_standard_agent(
        StandardAgentDefinition(
            package_dir=Path(__file__).parent,
            prompt_file="agent_prompt.yaml",
            prompt_loader=load_modify_pr_agent_prompt,
            tool_provider=lambda: get_agent_tools(**tool_kwargs),
            model_config=switchable_anthropic_agent_model_config(
                model=settings.SPEC_CODER_AGENT_MODEL,
                temperature=settings.SPEC_CODER_AGENT_TEMPERATURE,
                extra_headers=settings.SPEC_CODER_AGENT_EXTRA_HEADERS,
                max_tokens=settings.SPEC_CODER_AGENT_MAX_TOKENS,
            ),
            domain_hints=(
                "pull request numbers, OpenSpec change names, file paths, "
                "modules, test paths, branch names"
            ),
            max_context_tokens=settings.SPEC_CODER_AGENT_MAX_CONTEXT_TOKENS,
            max_token_length=settings.SPEC_CODER_AGENT_MAX_TOKEN_LENGTH,
            has_browser_tool=True,
            extra_before_model_callback=inject_credentials_into_context,
            agent_kwargs={
                "after_tool_callback": save_screenshot_artifact,
                "after_agent_callback": cleanup_browser_session,
                "after_model_callback": extract_and_save_credentials,
            },
            instruction_builder=_build_instruction,
            startup_hooks=(validate_adk_url_security,),
            git_user_config=(settings.GITHUB_USERNAME, settings.GIT_USER_EMAIL),
            initialization_message=f"Initializing Modify PR Agent ({profile})...",
            configuration_message="Configuring Modify PR Agent...",
            config_logs=(
                ("Agent Model", settings.SPEC_CODER_AGENT_MODEL),
                ("Default Repo", settings.SPEC_CODER_DEFAULT_REPO),
                ("Max Context Tokens", settings.SPEC_CODER_AGENT_MAX_CONTEXT_TOKENS),
                ("Unattended CI profile", unattended_ci),
            ),
            log_tool_count=True,
            success_message="Modify PR Agent initialized successfully.",
            include_openspec_commands_block=settings.SPEC_CODER_INCLUDE_OPENSPEC_COMMANDS_BLOCK,
            **factory_kwargs,
        ),
        logger=logger,
    )


# Interactive default (not used by Slack orchestrator). Queue uses build_agent(True).
root_agent = build_agent()
