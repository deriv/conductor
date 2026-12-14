"""Read-only Slack research agent.

Invoked as an ``AgentTool`` by other agents (wired through
``agent_utilities_bundle`` in ``src/tools/bundles.py``) to look up and read the
Slack workspace — channels, users, profiles, files, channel history, and
threads — without any ability to post, schedule, react, or modify anything.

It carries only the read-only Slack toolkit
(``src.tools.slack_toolkit.PHASE1_READONLY_TOOLS`` plus the Phase 2 read tools
when extended scopes are live) and the factory-injected ``fetch_slack_thread``.
Large-file upload tools, long-term memory writes, and handback/transfer are all
disabled to keep it a pure read-only tool.
"""

from pathlib import Path

from src.agents.factory import (
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.config.settings import settings
from src.logging import get_logger

from .prompts.load_prompt import load_slack_research_agent_prompt
from .tools.tool_manager import get_agent_tools

logger = get_logger(__name__)

root_agent = create_standard_agent(
    StandardAgentDefinition(
        package_dir=Path(__file__).parent,
        prompt_file="agent_prompt.yaml",
        prompt_loader=load_slack_research_agent_prompt,
        tool_provider=get_agent_tools,
        model_config=switchable_anthropic_agent_model_config(
            model=settings.SLACK_RESEARCH_AGENT_MODEL,
            temperature=settings.SLACK_RESEARCH_AGENT_TEMPERATURE,
            extra_headers=settings.SLACK_RESEARCH_AGENT_EXTRA_HEADERS,
            # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env cap).
            max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
        ),
        max_token_length=settings.MAX_TOKEN_LENGTH,
        # Read-only research tool: no file uploads, no memory writes, no
        # handback — it is only ever invoked as an AgentTool.
        include_large_file_block=False,
        include_long_term_memory=False,
        include_handback_block=False,
        initialization_message="Initializing Slack Research Agent...",
        configuration_message="Configuring Slack Research Agent...",
        config_logs=(("Agent Model", settings.SLACK_RESEARCH_AGENT_MODEL),),
        log_tool_count=True,
        success_message="Slack Research Agent initialized successfully.",
    ),
    logger=logger,
)
