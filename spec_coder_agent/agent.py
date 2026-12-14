"""Spec-based Coder agent."""

from pathlib import Path

from src import telemetry  # noqa: F401 # isort: skip

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse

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
from src.callbacks.context_evidence import deduplicate_file_reads
from src.logging import get_logger
from src.utils.issue_to_pr_ci_mode import spec_apply_ci_mode_operating_rules
from src.utils.spec_ci_unattended import (
    SPEC_CODER_CI_TOOL_KWARGS,
    SPEC_CODER_NON_UI_CI_TOOL_KWARGS,
    merge_tool_kwargs,
    spec_factory_kwargs,
)

from .config.settings import settings
from .config.validation import validate_adk_url_security
from .prompts.load_prompt import load_spec_coder_agent_prompt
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
        spec_apply_ci_mode_operating_rules=spec_apply_ci_mode_operating_rules(),
    )


def build_agent(*, unattended_ci: bool = False, non_ui: bool = False):
    """Build an Executor+Verifier agent. Slack uses the default; CI jobs use ``unattended_ci``.

    Tool/factory CI drops live in ``src.utils.spec_ci_unattended`` — do not
    copy them here.
    """
    ci_tool_kwargs = (
        SPEC_CODER_NON_UI_CI_TOOL_KWARGS if non_ui else SPEC_CODER_CI_TOOL_KWARGS
    )
    tool_kwargs = merge_tool_kwargs(unattended_ci, ci_tool_kwargs)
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

    async def unattended_before_model(
        callback_context: CallbackContext, llm_request: LlmRequest
    ) -> LlmResponse | None:
        if not non_ui:
            await inject_credentials_into_context(callback_context, llm_request)
        removed = deduplicate_file_reads(llm_request)
        logger.info("coder_context_deduplicated", removed_chars=removed)
        return None

    return create_standard_agent(
        StandardAgentDefinition(
            package_dir=Path(__file__).parent,
            prompt_file="agent_prompt.yaml",
            prompt_loader=load_spec_coder_agent_prompt,
            tool_provider=lambda: get_agent_tools(**tool_kwargs),
            model_config=switchable_anthropic_agent_model_config(
                model=settings.SPEC_CODER_AGENT_MODEL,
                temperature=settings.SPEC_CODER_AGENT_TEMPERATURE,
                extra_headers=settings.SPEC_CODER_AGENT_EXTRA_HEADERS,
                max_tokens=settings.SPEC_CODER_AGENT_MAX_TOKENS,
            ),
            domain_hints="OpenSpec change names, file paths, modules, test paths",
            max_context_tokens=settings.SPEC_CODER_AGENT_MAX_CONTEXT_TOKENS,
            max_token_length=settings.SPEC_CODER_AGENT_MAX_TOKEN_LENGTH,
            has_browser_tool=not non_ui,
            extra_before_model_callback=(
                unattended_before_model
                if unattended_ci
                else None
                if non_ui
                else inject_credentials_into_context
            ),
            agent_kwargs={
                "after_tool_callback": save_screenshot_artifact,
                "after_agent_callback": cleanup_browser_session,
                "after_model_callback": extract_and_save_credentials,
            }
            if not non_ui
            else {},
            instruction_builder=_build_instruction,
            startup_hooks=(validate_adk_url_security,),
            git_user_config=(settings.GITHUB_USERNAME, settings.GIT_USER_EMAIL),
            initialization_message=f"Initializing Spec-based Coder Agent ({profile})...",
            configuration_message="Configuring Spec-based Coder Agent...",
            config_logs=(
                ("Agent Model", settings.SPEC_CODER_AGENT_MODEL),
                ("Default Repo", settings.SPEC_CODER_DEFAULT_REPO),
                ("Max Context Tokens", settings.SPEC_CODER_AGENT_MAX_CONTEXT_TOKENS),
                ("Coverage Threshold", settings.SPEC_CODER_COVERAGE_THRESHOLD),
                ("Unattended CI profile", unattended_ci),
            ),
            log_tool_count=True,
            success_message="Spec-based Coder Agent initialized successfully.",
            include_openspec_commands_block=(
                settings.SPEC_CODER_INCLUDE_OPENSPEC_COMMANDS_BLOCK
                and not unattended_ci
            ),
            **factory_kwargs,
        ),
        logger=logger,
    )


root_agent = build_agent()


def build_non_ui_agent(*, unattended_ci: bool = True):
    """Build the CI-only coder profile without browser or visual tooling."""
    return build_agent(unattended_ci=unattended_ci, non_ui=True)
