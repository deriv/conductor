"""Shared callback builders for standard ADK agents."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse

from src.callbacks.context_manager import make_handle_mcp_errors


@dataclass(frozen=True, slots=True)
class StandardAgentCallbackConfig:
    """Inputs needed to build the standard tool callback."""

    max_token_length: int
    # When True, serve read_text_file/load_skill/load_skill_resource from a
    # deterministic session-state cache that survives context compression.
    # See make_handle_mcp_errors's enable_tool_result_cache for details.
    # Only agents that carry the browser tool opt in (StandardAgentDefinition.
    # has_browser_tool).
    enable_tool_result_cache: bool = False


@dataclass(frozen=True, slots=True)
class StandardAgentCallbacks:
    """Callbacks expected by standard ADK agents.

    ``before_model_callback`` is optional and should only be set for agents
    that need a non-summarization pre-model hook (e.g. periodic DB refresh).
    Context summarization is handled globally by ``ContextSummarizationPlugin``.
    """

    before_tool_callback: Callable[..., Any]
    before_model_callback: (
        Callable[
            [CallbackContext, LlmRequest],
            LlmResponse | None,
        ]
        | None
    ) = field(default=None)


def build_standard_callbacks(
    config: StandardAgentCallbackConfig,
) -> StandardAgentCallbacks:
    """Build the default tool callback for a standard agent.

    Context summarization is handled globally by ``ContextSummarizationPlugin``
    registered on the runner, so ``before_model_callback`` is left as ``None``.
    """
    return StandardAgentCallbacks(
        before_tool_callback=make_handle_mcp_errors(
            max_token_length=config.max_token_length,
            enable_tool_result_cache=config.enable_tool_result_cache,
        ),
    )


def chain_before_model_callbacks(
    *callbacks: Callable[[CallbackContext, LlmRequest], LlmResponse | None] | None,
) -> Callable[[CallbackContext, LlmRequest], LlmResponse | None]:
    """Run before-model callbacks in order until one returns a response.

    Awaits any callback that returns an awaitable so later callbacks (and the
    model call) do not start until the previous one has finished.
    """

    async def combined(
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        for callback in callbacks:
            if callback is None:
                continue
            response = callback(callback_context, llm_request)
            if inspect.isawaitable(response):
                response = await response
            if response is not None:
                return response
        return None

    return combined
