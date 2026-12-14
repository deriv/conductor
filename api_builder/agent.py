"""API Builder agent with Agentic RAG."""

from pathlib import Path

# Import telemetry first to ensure instrumentation happens before other imports
from src import telemetry  # noqa: F401 # isort: skip

from src.agents.factory import (
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.config.settings import settings
from src.logging import get_logger

from .config.validation import validate_adk_url_security
from .prompts.load_prompt import load_api_builder_agent_prompt
from .tools.tool_manager import get_agent_tools

logger = get_logger(__name__)

logger.debug("tools_based_prompt_active")


def _build_instruction(base_instruction: str) -> str:
    """Inject repository configuration into the prompt."""
    return base_instruction.format(
        github_org=settings.GITHUB_ORG,
        github_username=settings.GITHUB_USERNAME,
        api_builder_github_repository=settings.API_BUILDER_GITHUB_REPOSITORY,
        approved_branches=settings.API_BUILDER_SYNC_BRANCHES,
    )


root_agent = create_standard_agent(
    StandardAgentDefinition(
        package_dir=Path(__file__).parent,
        prompt_file="agent_prompt_tools_based.yaml",
        prompt_loader=load_api_builder_agent_prompt,
        tool_provider=get_agent_tools,
        model_config=switchable_anthropic_agent_model_config(
            model=settings.API_BUILDER_AGENT_MODEL,
            temperature=settings.API_BUILDER_AGENT_TEMP,
            extra_headers=settings.API_BUILDER_AGENT_EXTRA_HEADERS,
            # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env cap).
            max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
        ),
        domain_hints="workflow names, node names, branch names, repository names",
        max_context_tokens=settings.MAX_CONTEXT_TOKENS,
        max_token_length=settings.MAX_TOKEN_LENGTH,
        instruction_builder=_build_instruction,
        startup_hooks=(validate_adk_url_security,),
        initialization_message="Initializing API Builder Agent...",
        configuration_message="Configuring API Builder Agent...",
        config_logs=(
            ("Agent Model", settings.API_BUILDER_AGENT_MODEL),
            ("Agent Temperature", settings.API_BUILDER_AGENT_TEMP),
            ("Agent Extra Headers", settings.API_BUILDER_AGENT_EXTRA_HEADERS),
            ("Target GitHub Org", settings.GITHUB_ORG),
            ("GitHub Username", settings.GITHUB_USERNAME),
            ("GitHub Repository", settings.API_BUILDER_GITHUB_REPOSITORY),
        ),
        log_tool_count=True,
        success_message="Buildship Agent with Agentic RAG initialized successfully.",
    ),
    logger=logger,
)
