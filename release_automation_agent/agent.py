"""Release Automation agent."""

from pathlib import Path

# Import telemetry first to ensure instrumentation happens before other imports
from . import telemetry  # noqa: F401 # isort: skip

from src.agents.callbacks import StandardAgentCallbacks
from src.agents.factory import (
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.callbacks.write_confirmation import chain_write_confirmation_gate
from src.logging import get_logger

from .callbacks.error_handling import handle_mcp_errors
from .callbacks.workflow_confirmation import check_workflow_trigger_confirmation
from .config.settings import settings
from .prompts.load_prompt import load_agent_prompt
from .prompts.load_workflows import load_workflows, render_routing_table
from .tools.tool_manager import get_agent_tools

logger = get_logger(__name__)


def _build_instruction(base_instruction: str) -> str:
    """Append the workflow routing table to the base instruction."""
    workflows = load_workflows()
    logger.debug(
        "workflows_loaded", count=len(workflows), names=[w.name for w in workflows]
    )
    return base_instruction + "\n" + render_routing_table(workflows)


root_agent = create_standard_agent(
    StandardAgentDefinition(
        package_dir=Path(__file__).parent,
        prompt_file="agent_prompt.yaml",
        prompt_loader=load_agent_prompt,
        tool_provider=get_agent_tools,
        model_config=switchable_anthropic_agent_model_config(
            model=settings.RELEASE_AUTOMATION_AGENT_MODEL,
            temperature=settings.RELEASE_AUTOMATION_AGENT_TEMPERATURE,
            extra_headers=settings.RELEASE_AUTOMATION_AGENT_EXTRA_HEADERS,
            # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env cap).
            max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
        ),
        callbacks=StandardAgentCallbacks(
            # A person must confirm the run summary before trigger_github_workflow
            # (cron runs and allowlisted automation senders are pre-authorized).
            before_tool_callback=chain_write_confirmation_gate(
                check_workflow_trigger_confirmation,
                handle_mcp_errors,
            ),
        ),
        instruction_builder=_build_instruction,
        initialization_message="Initializing Release Automation Agent...",
        configuration_message="Configuring Release Automation Agent...",
        config_logs=(
            ("Agent Model", settings.RELEASE_AUTOMATION_AGENT_MODEL),
            ("Agent Temperature", settings.RELEASE_AUTOMATION_AGENT_TEMPERATURE),
            ("Agent Extra Headers", settings.RELEASE_AUTOMATION_AGENT_EXTRA_HEADERS),
        ),
        include_html_block=True,
        success_message="Release Automation Agent initialized successfully.",
    ),
    logger=logger,
)
