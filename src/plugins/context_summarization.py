"""Plugin that runs context summarization before every model call.

Centralises domain hints and token-limit configuration that were previously
scattered across per-agent ``before_model_callback`` closures.  Adding a new
agent only requires inserting one entry in ``AGENT_REGISTRY`` (with the
``domain_hints`` field set) — no other file needs touching.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin

from src.callbacks.context_manager import (
    make_handle_context_length_async,
    record_billed_prompt_tokens,
)
from src.config.agent_registry import (
    get_domain_hints,
    get_has_browser_tool,
    get_max_context_tokens,
)
from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

# Agents that run their own dedicated context-management callback
# (``discovery_agent.callbacks.context_compression.handle_context_length``)
# inside their own ``before_model_callback`` list.  They MUST be excluded from
# this global plugin: running both context managers on the same model call lets
# them fight over the shared session-state keys (``_ctx_summary`` /
# ``_ctx_original_count``).  One manager shrinks ``llm_request.contents`` below
# the count the other stored, tripping the ``current_count < stored_count``
# branch that drops all recent messages — erasing the agent's own tool history
# (e.g. screenshots just taken) and causing it to repeat the same step forever.
_SELF_MANAGED_CONTEXT_AGENTS: frozenset[str] = frozenset(
    {
        "web_quality_automation_engineer",
        "product_analyst_agent",
    }
)

# Per-agent context ceilings from settings (env-overridable). agent_registry
# cannot import settings, so do not put a number on AgentInfo — wire the
# settings attribute name here instead.
_LIVE_MAX_CONTEXT_TOKENS_SETTINGS: dict[str, str] = {
    "bughunt_agent": "BUGHUNT_MAX_CONTEXT_TOKENS",
    "issue_to_pr_agent": "ISSUE_TO_PR_MAX_CONTEXT_TOKENS",
    "spec_agent": "SPEC_AGENT_MAX_CONTEXT_TOKENS",
    "spec_coder_agent": "SPEC_CODER_AGENT_MAX_CONTEXT_TOKENS",
    "engineer_manager": "ENGINEER_MANAGER_MAX_CONTEXT_TOKENS",
}

# Agents whose model config reserves 128k output tokens instead of
# ``ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS`` (32,678). Keyed by each agent's
# ``agent_name`` (its ``prompts/*.yaml`` field, which is what
# ``callback_context.agent_name`` resolves to at runtime). Includes both
# ``max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS`` call sites
# (system_analysis specialists via ``agent_factory.py``) and agents that
# hardcode ``max_tokens=128_000`` (bughunt). Self-managed discovery agents
# also hardcode 128k but are excluded from this plugin — their fork
# subtracts ``settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS`` itself.
_LARGE_OUTPUT_AGENTS: frozenset[str] = frozenset(
    {
        "bughunt_agent",
        "bughunt_issue_extractor",
        "business_rules_agent",
        "code_review_agent",
        "security_review_agent",
        "api_builder_agent",
        "release_automation_agent",
        "issue_to_pr_agent",
        "github_project_agent",
        "api_agent",
        "slack_research_agent",
        "engineer_manager",
        "system_analysis_agent",
        "traffic_system_analyst",
        "incident_io_analyst",
    }
)

# Per-agent output reservation (the agent's ``max_tokens``), by settings
# attribute name.  Providers count input + reserved output against a single
# context window, so the budget check must subtract this; agents that reserve a
# large response (``spec_coder_agent`` reserves 128k) lose that much input room.
# Agents absent here fall back to ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS, which is
# what ``build_anthropic_model`` uses when no per-agent max is configured.
_MAX_OUTPUT_TOKENS_SETTINGS: dict[str, str] = {
    "spec_agent": "SPEC_AGENT_MAX_TOKENS",
    "spec_coder_agent": "SPEC_CODER_AGENT_MAX_TOKENS",
    **dict.fromkeys(_LARGE_OUTPUT_AGENTS, "ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS"),
}


class ContextSummarizationPlugin(BasePlugin):
    """Run context summarization before each model call for all registered agents.

    Domain hints and optional per-agent ``max_context_tokens`` are looked up from
    ``AGENT_REGISTRY``, making the agent registry the single source of truth.
    Closures are built lazily and cached by ``(domain_hints, max_context_tokens)``
    so identical configurations share one closure instance.

    Summarization LLM calls use ``auxiliary_acompletion_content`` so the ADK
    event loop stays unblocked under concurrent ``/run_sse`` streams.
    """

    def __init__(self) -> None:
        super().__init__(name="context_summarization")
        self._callbacks: dict[
            tuple[str, int, bool, int], Callable[..., Awaitable[LlmResponse | None]]
        ] = {}

    def _get_callback(
        self,
        domain_hints: str,
        max_context_tokens: int,
        *,
        enable_tool_result_cache: bool = False,
        max_output_tokens: int = 0,
    ) -> Callable[..., Awaitable[LlmResponse | None]]:
        """Return a cached async ``handle_context_length`` for the given config."""
        key = (
            domain_hints,
            max_context_tokens,
            enable_tool_result_cache,
            max_output_tokens,
        )
        if key not in self._callbacks:
            self._callbacks[key] = make_handle_context_length_async(
                domain_hints=domain_hints,
                max_context_tokens=max_context_tokens,
                enable_tool_result_cache=enable_tool_result_cache,
                max_output_tokens=max_output_tokens,
            )
        return self._callbacks[key]

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Summarize conversation history when context exceeds the token limit."""
        agent_name = callback_context.agent_name
        if agent_name in _SELF_MANAGED_CONTEXT_AGENTS:
            # This agent owns its context management; skip the global plugin so
            # the two managers do not corrupt the shared summary state.
            logger.debug(
                "context_summarization_plugin_skipped_self_managed_agent",
                agent_name=agent_name,
            )
            return None
        domain_hints = get_domain_hints(agent_name)
        live_setting = _LIVE_MAX_CONTEXT_TOKENS_SETTINGS.get(agent_name)
        max_context_tokens = (
            (getattr(settings, live_setting) if live_setting else None)
            or get_max_context_tokens(agent_name)
            or settings.MAX_CONTEXT_TOKENS
        )
        enable_tool_result_cache = get_has_browser_tool(agent_name) or (
            agent_name == settings.ORCHESTRATOR_AGENT_NAME
        )
        output_setting = _MAX_OUTPUT_TOKENS_SETTINGS.get(agent_name)
        max_output_tokens = (
            getattr(settings, output_setting) if output_setting else None
        ) or settings.ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS
        return await self._get_callback(
            domain_hints,
            max_context_tokens,
            enable_tool_result_cache=enable_tool_result_cache,
            max_output_tokens=max_output_tokens,
        )(callback_context, llm_request)

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Record the provider's billed prompt size for next turn's calibration.

        Runs for every agent, including the self-managed ones excluded from
        ``before_model_callback`` above — their own context-management fork
        still needs this turn's billed usage to calibrate its own estimate.
        """
        record_billed_prompt_tokens(callback_context, llm_response)
        return None
