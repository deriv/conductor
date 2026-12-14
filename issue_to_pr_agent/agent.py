"""Issue-to-PR agent."""

from pathlib import Path

# Import telemetry first to ensure instrumentation happens before other imports
from src import telemetry  # noqa: F401 # isort: skip

from google.adk.agents.callback_context import CallbackContext

from src.agents.callbacks import (
    StandardAgentCallbackConfig,
    StandardAgentCallbacks,
    build_standard_callbacks,
)
from src.agents.factory import (
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.logging import get_logger
from src.tools.authz import AgentAuthorizationError, check_write_access
from src.utils.issue_to_pr_ci_mode import ci_mode_operating_rules

from .callbacks.plan_approval import (
    detect_plan_approval_from_user_message,
    make_chained_before_tool_callback,
)
from .config.settings import settings
from .prompts.load_prompt import load_issue_to_pr_agent_prompt
from .tools.tool_manager import get_agent_tools

logger = get_logger(__name__)

_base_callbacks = build_standard_callbacks(
    StandardAgentCallbackConfig(max_token_length=settings.MAX_TOKEN_LENGTH),
)
_callbacks = StandardAgentCallbacks(
    before_tool_callback=make_chained_before_tool_callback(
        _base_callbacks.before_tool_callback,
    ),
)


def _issue_to_pr_before_agent_callback(
    callback_context: CallbackContext,
) -> None:
    """Fail-fast write-access check at agent entry.

    This is a belt-and-suspenders guard: individual tools already carry
    ``@require_access(level="write")``.  This callback rejects the entire
    invocation before any model call if the caller does not hold write access,
    which is the cheapest place to block unauthenticated or read-only callers.
    """
    detect_plan_approval_from_user_message(callback_context)
    try:
        check_write_access(tool_name="issue_to_pr_agent")
    except AgentAuthorizationError as exc:
        logger.warning("issuetopr_entry_level_write_access_denied", error=exc)
        raise


def _build_instruction(base_instruction: str) -> str:
    """Inject runtime GitHub metadata into the prompt."""
    return base_instruction.format(
        github_org=settings.GITHUB_ORG,
        github_username=settings.GITHUB_USERNAME,
        allowed_github_orgs=settings.ALLOWED_GITHUB_ORGS,
        issue_to_pr_shared_workflow_doc_url=settings.ISSUE_TO_PR_SHARED_WORKFLOW_DOC_URL,
        ci_mode_operating_rules=ci_mode_operating_rules(),
        go_service_template_repo=settings.ISSUE_TO_PR_GO_SERVICE_TEMPLATE_REPO,
        max_review_cycles=settings.ISSUE_TO_PR_MAX_REVIEW_CYCLES,
    )


def build_agent(*, unattended_ci: bool = False):
    """Build the interactive agent or a lean unattended CI clone."""
    return create_standard_agent(
        StandardAgentDefinition(
            package_dir=Path(__file__).parent,
            prompt_file="agent_prompt.yaml",
            prompt_loader=load_issue_to_pr_agent_prompt,
            tool_provider=lambda: get_agent_tools(
                include_slack_surface=not unattended_ci,
            ),
            model_config=switchable_anthropic_agent_model_config(
                model=settings.ISSUE_TO_PR_AGENT_MODEL,
                temperature=settings.ISSUE_TO_PR_AGENT_TEMPERATURE,
                extra_headers=settings.ISSUE_TO_PR_AGENT_EXTRA_HEADERS,
                # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env cap).
                max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
            ),
            callbacks=_callbacks,
            domain_hints=(
                "repository names, GitHub issue numbers, branch names, file paths, "
                "commit messages, pull request titles"
            ),
            instruction_builder=_build_instruction,
            git_user_config=(
                settings.GITHUB_USERNAME,
                settings.GIT_USER_EMAIL,
            ),
            initialization_message="Initializing Issue-to-PR Agent...",
            configuration_message="Configuring Issue-to-PR Agent...",
            config_logs=(
                ("Agent Model", settings.ISSUE_TO_PR_AGENT_MODEL),
                ("Agent Temperature", settings.ISSUE_TO_PR_AGENT_TEMPERATURE),
                ("Agent Extra Headers", settings.ISSUE_TO_PR_AGENT_EXTRA_HEADERS),
                ("GitHub Username", settings.GITHUB_USERNAME),
                ("Allowed GitHub Organizations", settings.ALLOWED_GITHUB_ORGS),
                (
                    "OpenSpec Commands Block",
                    settings.ISSUE_TO_PR_INCLUDE_OPENSPEC_COMMANDS_BLOCK,
                ),
            ),
            log_tool_count=True,
            success_message="Issue-to-PR Agent initialized successfully.",
            include_openspec_commands_block=settings.ISSUE_TO_PR_INCLUDE_OPENSPEC_COMMANDS_BLOCK,
            include_pdf_image_block=not unattended_ci,
            include_slack_card_block=not unattended_ci,
            include_slack_thread_block=not unattended_ci,
            include_large_file_block=not unattended_ci,
            # Belt-and-suspenders: re-check write access at agent-entry time, before
            # any model/tool calls, so unauthenticated callers are rejected cheaply.
            agent_kwargs={
                "before_agent_callback": _issue_to_pr_before_agent_callback,
            },
        ),
        logger=logger,
    )


root_agent = build_agent()
