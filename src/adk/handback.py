"""Helpers for returning control to a parent agent when appropriate.

This module provides two mechanisms:
1) A prompt block that instructs a specialist agent when to transfer back to its parent.
2) An after-agent callback that enforces the handback for mid-level orchestrators
   that must always return control after every delegation cycle.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

HANDBACK_PROMPT_TEMPLATE = """
### Routing Back to Parent Agent

You are a specialist agent invoked by the `{parent_name}` orchestrator.
Your primary responsibility is to handle tasks that fall within your area of expertise.

**Transfer control back to `{parent_name}` ONLY when the request is out of scope from the start:**
- The user's request is outside your capabilities or domain of expertise and you cannot handle any part of it.
- You have determined that a different agent would be better suited to handle the task.

**When you lack a local capability:**
1. Call `search_agent_capabilities` once with a short description of the missing job.
2. Treat the result as a routing hint only — never invoke another agent's tools yourself.
3. If matches are returned, briefly name the best matching specialist to the user.
4. Call `transfer_to_agent` with `agent_name="{parent_name}"` so the orchestrator
   can apply authorization, confirmation, and delegation.
5. If there are no matches, still transfer back to `{parent_name}` without inventing a target.

**Completing a task is NEVER a reason to route back.**
After finishing your work, remain available in the conversation — the user may have follow-up
questions or additional requests that you are capable of handling.

**Do NOT transfer back to `{parent_name}` when:**
- You have successfully completed the user's request.
- You have just finished responding, even if you have nothing more to add.
- The user is asking a follow-up question that you are able to answer.
- You are still in the middle of completing a task.
- You can handle the request with your own tools — do not search in that case.

**Intermediate orchestrators:** If you are an orchestrator and one of your
sub-agents has just finished its task and returned control to you, do NOT
transfer back to `{parent_name}` just because the sub-agent completed. Wait for
the user's next message. Only transfer if that next message falls outside your
collective capabilities.

When a handback is needed:
- Briefly explain to the user why you cannot handle the request.
- Call `transfer_to_agent` with `agent_name="{parent_name}"` so the orchestrator
  can route the request to the appropriate agent.
- Do NOT hand back between intermediate tool calls inside the same turn.
""".strip()


def make_ensure_handback(
    *,
    parent_name: str | None = None,
) -> Callable[[Any], Any | None]:
    """Create an after-agent callback that forces transfer back to the parent.

    If *parent_name* is None, the callback derives the target from the live
    agent's `parent_agent` relationship.
    """

    def ensure_handback(callback_context: Any) -> Any | None:  # noqa: ANN401
        agent = getattr(
            getattr(callback_context, "_invocation_context", None), "agent", None
        )
        if agent is None:
            return None

        resolved_parent = parent_name
        if resolved_parent is None:
            parent_agent = getattr(agent, "parent_agent", None)
            resolved_parent = (
                getattr(parent_agent, "name", None) if parent_agent else None
            )

        if not resolved_parent:
            return None

        actions = getattr(callback_context, "_event_actions", None)
        if actions is None:
            return None

        # If the model already triggered a transfer, do not override it.
        if getattr(actions, "transfer_to_agent", None):
            return None

        actions.transfer_to_agent = resolved_parent  # noqa: B010
        return None

    return ensure_handback


def chain_after_agent_callbacks(
    *callbacks: Callable[[Any], Any | None] | None,
) -> Callable[[Any], Any | None]:
    """Chain after-agent callbacks, swallowing exceptions.

    Awaits any callback that returns an awaitable (ADK supports both sync and
    async ``after_agent_callback``s and awaits the chained callback's return
    value itself, so this must await inner callbacks explicitly rather than
    dropping their coroutines on the floor).

    This must never raise: cleanup/handback failures must not surface as agent errors.
    """

    async def chained(callback_context: Any) -> Any | None:  # noqa: ANN401
        for cb in callbacks:
            if cb is None:
                continue
            try:
                result = cb(callback_context)
                if inspect.isawaitable(result):
                    await result
            except Exception:  # nosec B112
                # Never fail the agent invocation due to cleanup/handback logic.
                continue
        return None

    return chained


# ADK's ``before_agent_callback`` has the exact same call contract as
# ``after_agent_callback`` (callback_context -> Optional[Content], sync or
# async, exceptions must not fail the run), so the same chaining helper
# applies. Alias kept for readability at call sites.
chain_before_agent_callbacks = chain_after_agent_callbacks


def chain_after_model_callbacks(
    *callbacks: Callable[..., Any | None] | None | list | tuple,
) -> Callable[..., Any | None]:
    """Chain after-model callbacks; each receives (callback_context, llm_response).

    Accepts single callables or nested lists/tuples (as ADK allows for
    ``after_model_callback``). Awaits any callback that returns an awaitable (see
    ``chain_after_agent_callbacks`` for why). Swallows exceptions so telemetry
    never fails a turn.
    """
    flattened: list[Callable[..., Any | None]] = []
    for cb in callbacks:
        if cb is None:
            continue
        if isinstance(cb, list | tuple):
            flattened.extend(c for c in cb if c is not None)
        else:
            flattened.append(cb)

    async def chained(callback_context: Any, llm_response: Any) -> Any | None:  # noqa: ANN401
        for cb in flattened:
            try:
                result = cb(callback_context, llm_response)
                if inspect.isawaitable(result):
                    await result
            except Exception:  # nosec B112
                continue
        return None

    return chained
