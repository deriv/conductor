"""Bughunt agent — dumps a bughunt Slack channel to a text file for verification."""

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

from .prompts.load_prompt import load_bughunt_agent_prompt
from .tools.tool_manager import get_agent_tools

logger = get_logger(__name__)


def _build_instruction(base_instruction: str) -> str:
    """Inject the target GitHub issue repo into the prompt template.

    Substitutes rather than ``str.format``s so that the prompt's other ``{...}``
    placeholders survive import and reach ADK's per-run session-state injection.
    """
    return base_instruction.replace("{bughunt_issue_repo}", settings.BUGHUNT_ISSUE_REPO)


root_agent = create_standard_agent(
    StandardAgentDefinition(
        package_dir=Path(__file__).parent,
        prompt_file="agent_prompt.yaml",
        prompt_loader=load_bughunt_agent_prompt,
        tool_provider=get_agent_tools,
        model_config=switchable_anthropic_agent_model_config(
            model=settings.BUGHUNT_AGENT_MODEL,
            temperature=settings.BUGHUNT_AGENT_TEMPERATURE,
            extra_headers=settings.BUGHUNT_AGENT_EXTRA_HEADERS,
            # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env cap).
            max_tokens=128_000,
        ),
        domain_hints="Slack channel ids, channel names, file paths, GitHub issue repos",
        max_context_tokens=settings.MAX_CONTEXT_TOKENS,
        max_token_length=settings.MAX_TOKEN_LENGTH,
        instruction_builder=_build_instruction,
        initialization_message="Initializing QA Manager...",
        configuration_message="Configuring QA Manager...",
        config_logs=(
            ("Agent Model", settings.BUGHUNT_AGENT_MODEL),
            (
                "Vision Model",
                settings.BUGHUNT_VISION_MODEL or settings.BUGHUNT_AGENT_MODEL,
            ),
            ("Dump Dir", settings.BUGHUNT_DUMP_DIR),
            ("Issue Repo", settings.BUGHUNT_ISSUE_REPO),
        ),
        log_tool_count=True,
        success_message="QA Manager initialized successfully.",
        include_html_block=True,
    ),
    logger=logger,
)
