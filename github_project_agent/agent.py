"""GitHub Project board agent."""

from pathlib import Path

from src import telemetry  # noqa: F401 # isort: skip

from src.agents.factory import (
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.logging import get_logger

from .config.settings import settings
from .prompts.load_prompt import load_github_project_agent_prompt
from .tools.tool_manager import get_agent_tools

logger = get_logger(__name__)


def _build_instruction(base_instruction: str) -> str:
    """Inject GitHub org context into the prompt template."""
    return base_instruction.format(
        github_org=settings.GITHUB_PROJECT_AGENT_DEFAULT_OWNER,
        github_username=settings.GITHUB_USERNAME,
        default_project_number=settings.GITHUB_PROJECT_AGENT_DEFAULT_PROJECT_NUMBER,
        default_project_title=settings.GITHUB_PROJECT_AGENT_DEFAULT_PROJECT_TITLE,
    )


root_agent = create_standard_agent(
    StandardAgentDefinition(
        package_dir=Path(__file__).parent,
        prompt_file="agent_prompt.yaml",
        prompt_loader=load_github_project_agent_prompt,
        tool_provider=get_agent_tools,
        model_config=switchable_anthropic_agent_model_config(
            model=settings.GITHUB_PROJECT_AGENT_MODEL,
            temperature=settings.GITHUB_PROJECT_AGENT_TEMPERATURE,
            extra_headers=settings.GITHUB_PROJECT_AGENT_EXTRA_HEADERS,
            # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env cap).
            max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
        ),
        domain_hints=(
            "gh project commands, project numbers, item IDs, field IDs, "
            "issue/PR URLs, Status values, pull request numbers, repository names, "
            "create_github_issue, assign_github_issue, list_github_issues, fetch_github_issue, "
            "comment_on_github_issue, close_github_issue, list_github_labels, "
            "create_github_label, upload_screenshot_to_github, search_repositories, "
            "gh_pr_link_issue, gh_pr_update_description, gh_pr_comment"
        ),
        max_context_tokens=settings.MAX_CONTEXT_TOKENS,
        max_token_length=settings.MAX_TOKEN_LENGTH,
        instruction_builder=_build_instruction,
        initialization_message="Initializing GitHub Project Agent...",
        configuration_message="Configuring GitHub Project Agent...",
        config_logs=(
            ("Agent Model", settings.GITHUB_PROJECT_AGENT_MODEL),
            ("Default Board Owner", settings.GITHUB_PROJECT_AGENT_DEFAULT_OWNER),
            (
                "Default Project Number",
                settings.GITHUB_PROJECT_AGENT_DEFAULT_PROJECT_NUMBER,
            ),
        ),
        log_tool_count=True,
        success_message="GitHub Project Agent initialized successfully.",
    ),
    logger=logger,
)
