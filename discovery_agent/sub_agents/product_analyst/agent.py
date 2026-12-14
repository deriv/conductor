"""Product Analyst sub-agent.

A read-only product-analytics specialist backed by the PostHog MCP server.
Owned by the parent ``web_quality_automation_engineer``; delegated to whenever
a task needs real usage data (funnels, paths, retention, trends, session
recordings, error tracking, logs) before any browser verification.
"""

from __future__ import annotations

from pathlib import Path

from google.adk.agents import LlmAgent
from google.genai.types import GenerateContentConfig

from discovery_agent.callbacks.context_compression import handle_context_length
from discovery_agent.callbacks.cost_tracking import track_session_cost_after_model
from discovery_agent.callbacks.error_handling import handle_mcp_errors
from discovery_agent.prompts import load_discovery_agent_prompt
from src.adk.artifact_loader import load_artifact_references
from src.agents.factory import (
    LARGE_FILE_BLOCK,
    PDF_IMAGE_BLOCK,
    switchable_anthropic_agent_model_config,
)
from src.agents.long_term_memory import (
    inject_memory_instruction,
    inject_memory_tools,
    wrap_memory_after_agent_callback,
    wrap_memory_before_agent_callback,
)
from src.config.settings import settings

from .tools.tool_manager import get_product_analyst_agent_tools

_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "product_analyst.yaml"
_prompt = load_discovery_agent_prompt(_PROMPT_PATH)

_product_instruction = inject_memory_instruction(
    _prompt.agent_instruction + LARGE_FILE_BLOCK + PDF_IMAGE_BLOCK
)

product_analyst_agent = LlmAgent(
    model=switchable_anthropic_agent_model_config(
        model=settings.WEB_QUALITY_AUTOMATION_ENGINEER_MODEL,
        temperature=settings.WEB_QUALITY_AUTOMATION_ENGINEER_TEMPERATURE,
        extra_headers=settings.WEB_QUALITY_AUTOMATION_ENGINEER_EXTRA_HEADERS,
        # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env cap).
        max_tokens=128_000,
        max_retries=settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES,
    ).build(),
    generate_content_config=GenerateContentConfig(
        temperature=settings.WEB_QUALITY_AUTOMATION_ENGINEER_TEMPERATURE,
    ),
    name=_prompt.agent_name,
    description=_prompt.agent_description,
    instruction=_product_instruction,
    tools=inject_memory_tools(get_product_analyst_agent_tools()),
    before_tool_callback=handle_mcp_errors,
    before_model_callback=[handle_context_length, load_artifact_references],
    after_model_callback=[track_session_cost_after_model],
    before_agent_callback=wrap_memory_before_agent_callback(None),
    after_agent_callback=wrap_memory_after_agent_callback(None),
)
