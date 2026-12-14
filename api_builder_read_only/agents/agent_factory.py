"""Factory for creating read-only BuildShip API workflow agents."""

from dataclasses import dataclass
from pathlib import Path

from business_rules.callbacks.error_handling import handle_mcp_errors
from src.agents import (
    ReadonlyAgentDefinition,
    StandardAgentCallbacks,
    build_readonly_agent,
    readonly_compatible_model_config,
)
from src.logging import get_logger

from ..config.settings import settings
from ..prompts.load_prompt import load_buildship_agent_prompt
from ..tools.tool_manager import get_agent_tools

logger = get_logger(__name__)


@dataclass(slots=True)
class AgentConfig:
    """Configuration for creating a read-only BuildShip agent."""

    prompt_file: str
    agent_log_name: str
    branch: str


def create_readonly_agent(config: AgentConfig):
    """Create a read-only BuildShip API workflow agent."""
    # before_model_callback intentionally omitted: context summarization is
    # handled globally by ContextSummarizationPlugin registered on the runner.
    callbacks = StandardAgentCallbacks(
        before_tool_callback=handle_mcp_errors,
    )

    return build_readonly_agent(
        ReadonlyAgentDefinition(
            package_dir=Path(__file__).parent.parent,
            prompt_file=config.prompt_file,
            agent_log_name=config.agent_log_name,
            prompt_loader=load_buildship_agent_prompt,
            tool_provider=lambda: get_agent_tools(branch=config.branch),
            model_config=readonly_compatible_model_config(
                model=settings.API_BUILDER_READONLY_AGENT_MODEL,
                temperature=settings.BUSINESS_RULES_AGENT_TEMPERATURE,
                extra_headers=settings.BUSINESS_RULES_AGENT_EXTRA_HEADERS,
            ),
            callbacks=callbacks,
            config_logs=(
                ("Storage Backend", "supabase"),
                ("Agent Model", settings.API_BUILDER_READONLY_AGENT_MODEL),
                ("Agent Temperature", settings.BUSINESS_RULES_AGENT_TEMPERATURE),
                ("BuildShip Branch", config.branch),
            ),
        ),
        logger=logger,
    )
