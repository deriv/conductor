"""API agent (read-only API contract / authentication reference)."""

from pathlib import Path

from src import telemetry  # noqa: F401 # isort: skip

from src.agents.factory import (
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.logging import get_logger

from .config.settings import settings
from .prompts.load_prompt import load_api_agent_prompt
from .tools.tool_manager import get_agent_tools

logger = get_logger(__name__)

root_agent = create_standard_agent(
    StandardAgentDefinition(
        package_dir=Path(__file__).parent,
        prompt_file="agent_prompt.yaml",
        prompt_loader=load_api_agent_prompt,
        tool_provider=get_agent_tools,
        model_config=switchable_anthropic_agent_model_config(
            model=settings.API_AGENT_MODEL,
            temperature=settings.API_AGENT_TEMPERATURE,
            extra_headers=settings.API_AGENT_EXTRA_HEADERS,
            # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env cap).
            max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
        ),
        domain_hints=(
            "API paths, HTTP methods, operation IDs, scope names, "
            "client credential IDs, resource server identifiers"
        ),
        max_context_tokens=settings.MAX_CONTEXT_TOKENS,
        max_token_length=settings.MAX_TOKEN_LENGTH,
        # Pure reference Q&A: no Slack cards, staged files, PDFs, or thread fetching.
        include_data_fidelity_block=False,
        include_slack_card_block=False,
        include_large_file_block=False,
        include_pdf_image_block=False,
        include_slack_thread_block=False,
        initialization_message="Initializing API Agent...",
        configuration_message="Configuring API Agent...",
        config_logs=(
            ("Agent Model", settings.API_AGENT_MODEL),
            ("Agent Temperature", settings.API_AGENT_TEMPERATURE),
        ),
        log_tool_count=True,
        success_message="API Agent initialized successfully.",
    ),
    logger=logger,
)
