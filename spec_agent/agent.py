"""Spec agent (OpenSpec Planner)."""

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
from src.logging import get_logger
from src.utils.issue_to_pr_ci_mode import issue_to_spec_ci_mode_operating_rules
from src.utils.spec_ci_unattended import (
    SPEC_AGENT_CI_TOOL_KWARGS,
    merge_tool_kwargs,
    spec_factory_kwargs,
)

from .callbacks.ci_loop_guard import compact_unattended_planner_context
from .config.settings import settings
from .config.validation import validate_adk_url_security
from .prompts.load_prompt import load_spec_agent_prompt
from .tools.tool_manager import get_agent_tools

logger = get_logger(__name__)


async def _unattended_before_model(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> LlmResponse | None:
    await inject_credentials_into_context(callback_context, llm_request)
    return compact_unattended_planner_context(callback_context, llm_request)


def _build_instruction(base_instruction: str) -> str:
    """Inject runtime config into the prompt template."""
    return base_instruction.format(
        github_org=settings.GITHUB_ORG,
        github_username=settings.GITHUB_USERNAME,
        go_service_template_repo=settings.ISSUE_TO_PR_GO_SERVICE_TEMPLATE_REPO,
        spec_to_pr_org_workflow_doc_url=settings.SPEC_TO_PR_ORG_WORKFLOW_DOC_URL,
        issue_to_spec_shared_workflow_doc_url=settings.ISSUE_TO_SPEC_SHARED_WORKFLOW_DOC_URL,
        issue_to_spec_ci_mode_operating_rules=issue_to_spec_ci_mode_operating_rules(),
    )


def build_agent(*, unattended_ci: bool = False):
    """Build a Planner agent. Slack uses the default; CI jobs use ``unattended_ci``.

    Tool/factory CI drops live in ``src.utils.spec_ci_unattended`` — do not
    copy them here.
    """
    tool_kwargs = merge_tool_kwargs(unattended_ci, SPEC_AGENT_CI_TOOL_KWARGS)
    factory_kwargs = spec_factory_kwargs(
        unattended_ci,
        {
            "include_mermaid_usage_block": True,
            "include_pdf_report_block": True,
            "include_html_block": True,
            "html_block": SPEC_HTML_BLOCK,
        },
    )
    profile = "unattended CI" if unattended_ci else "interactive"
    return create_standard_agent(
        StandardAgentDefinition(
            package_dir=Path(__file__).parent,
            prompt_file="agent_prompt.yaml",
            prompt_loader=load_spec_agent_prompt,
            tool_provider=lambda: get_agent_tools(**tool_kwargs),
            model_config=switchable_anthropic_agent_model_config(
                model=settings.SPEC_AGENT_MODEL,
                temperature=settings.SPEC_AGENT_TEMPERATURE,
                extra_headers=settings.SPEC_AGENT_EXTRA_HEADERS,
                max_tokens=settings.SPEC_AGENT_MAX_TOKENS,
            ),
            domain_hints="file paths, branch names, repository names, service names, spec document paths",
            max_context_tokens=settings.SPEC_AGENT_MAX_CONTEXT_TOKENS,
            max_token_length=settings.SPEC_AGENT_MAX_TOKEN_LENGTH,
            # Keep cache hits and skill retention; the CI runner separately disables
            # redundant file-cache injection into the model prompt.
            has_browser_tool=True,
            extra_before_model_callback=(
                _unattended_before_model
                if unattended_ci
                else inject_credentials_into_context
            ),
            agent_kwargs={
                "after_tool_callback": save_screenshot_artifact,
                "after_agent_callback": cleanup_browser_session,
                "after_model_callback": extract_and_save_credentials,
            },
            instruction_builder=_build_instruction,
            startup_hooks=(validate_adk_url_security,),
            git_user_config=(settings.GITHUB_USERNAME, settings.GIT_USER_EMAIL),
            initialization_message=f"Initializing Spec Agent ({profile})...",
            configuration_message="Configuring Spec Agent...",
            config_logs=(
                ("Agent Model", settings.SPEC_AGENT_MODEL),
                ("Agent Temperature", settings.SPEC_AGENT_TEMPERATURE),
                ("Agent Extra Headers", settings.SPEC_AGENT_EXTRA_HEADERS),
                ("Target GitHub Org", settings.GITHUB_ORG),
                ("GitHub Username", settings.GITHUB_USERNAME),
                (
                    "Go Service Template Repo",
                    settings.ISSUE_TO_PR_GO_SERVICE_TEMPLATE_REPO,
                ),
                ("Unattended CI profile", unattended_ci),
            ),
            log_tool_count=True,
            success_message="Spec Agent initialized successfully.",
            include_openspec_commands_block=(
                settings.SPEC_AGENT_INCLUDE_OPENSPEC_COMMANDS_BLOCK
                and not unattended_ci
            ),
            **factory_kwargs,
        ),
        logger=logger,
    )


root_agent = build_agent()
