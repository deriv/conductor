"""Shared long-term memory wiring for all ADK agents."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from google.adk.tools.load_memory_tool import load_memory

from src.adk.handback import chain_after_agent_callbacks, chain_before_agent_callbacks
from src.config.settings import settings
from src.tools.async_offload import offload_sync_tool

LONG_TERM_MEMORY_BLOCK = """
### Long-Term Memory

You have long-term memory from past conversations with this user. Memory is saved automatically after each turn.

- Use `load_memory(query)` when the user refers to something from a previous conversation, asks what you discussed before, or needs context you do not have in the current thread.
- Pass a **natural-language question or topic** (semantic search handles paraphrases).
- **Include concrete identifiers** when known (ticket IDs, project names, people, channel names) — full-text search boosts exact matches.
- If memory returns nothing useful, say so and continue with the information available in the current thread.
""".strip()


def memory_enabled() -> bool:
    """Return True when the Supabase ADK memory service is active."""
    return settings.ADK_MEMORY_SERVICE_ENABLED


def inject_memory_tools(tools: Sequence[Any]) -> list[Any]:
    """Prepend ``load_memory`` when memory is enabled (dedupe by tool name).

    Sync FunctionTools are offloaded so ADK does not run them on uvicorn's
    loop (that freeze dropped Slack ``ensure_session`` TCP connects).
    """
    if not memory_enabled():
        out = list(tools)
    else:
        names = {getattr(t, "__name__", None) for t in tools}
        if getattr(load_memory, "__name__", "load_memory") in names:
            out = list(tools)
        else:
            out = [load_memory, *tools]
    return [offload_sync_tool(t) for t in out]


def inject_memory_instruction(instruction: str) -> str:
    """Append the shared long-term memory prompt block when memory is enabled."""
    if not memory_enabled():
        return instruction
    return instruction + "\n\n" + LONG_TERM_MEMORY_BLOCK


def wrap_memory_after_agent_callback(
    existing: Callable[[Any], Any | None] | None,
) -> Callable[[Any], Any | None]:
    """Chain memory save first, then any agent-specific after_agent callback."""
    from slack_orchestrator.callbacks.session_memory import (  # noqa: PLC0415
        save_session_to_memory_callback,
    )

    if not memory_enabled():
        if existing is not None:
            return chain_after_agent_callbacks(existing)
        return chain_after_agent_callbacks()

    return chain_after_agent_callbacks(
        save_session_to_memory_callback,
        existing,
    )


def wrap_memory_before_agent_callback(
    existing: Callable[[Any], Any | None] | None,
) -> Callable[[Any], Any | None]:
    """Await the previous turn's background memory save, then any existing callback.

    ``save_session_to_memory_callback`` schedules the save in the background so
    the run (and the Slack SSE stream) can close right after the final event;
    this before-agent hook restores the "memory is saved before the next turn
    reads it" invariant.
    """
    from slack_orchestrator.callbacks.session_memory import (  # noqa: PLC0415
        await_pending_memory_save,
    )

    if not memory_enabled():
        if existing is not None:
            return chain_before_agent_callbacks(existing)
        return chain_before_agent_callbacks()

    return chain_before_agent_callbacks(
        await_pending_memory_save,
        existing,
    )


_MEMORY_AUTO_INJECTED_KEY = "_memory_auto_injected"


def _latest_user_text(llm_request: Any) -> str:
    contents = getattr(llm_request, "contents", None) or []
    for content in reversed(list(contents)):
        if getattr(content, "role", None) != "user":
            continue
        parts = getattr(content, "parts", None) or []
        texts = [
            getattr(part, "text", "") or ""
            for part in parts
            if getattr(part, "text", None)
        ]
        joined = "\n".join(texts).strip()
        if joined:
            return joined
    return ""


def _entry_text(entry: Any) -> str:
    content = getattr(entry, "content", None)
    parts = getattr(content, "parts", None) or []
    texts = [getattr(part, "text", "") or "" for part in parts]
    return " ".join(t.strip() for t in texts if t.strip())


async def auto_inject_memories(callback_context: Any, llm_request: Any) -> None:
    """Prepend top-k long-term memories so recall does not depend on load_memory."""
    if not memory_enabled():
        return
    state = getattr(callback_context, "state", None)
    if state is not None and state.get(_MEMORY_AUTO_INJECTED_KEY):
        return
    invocation = getattr(callback_context, "_invocation_context", None)
    memory_service = getattr(invocation, "memory_service", None) if invocation else None
    session = getattr(invocation, "session", None) if invocation else None
    if memory_service is None or session is None:
        return
    query = _latest_user_text(llm_request)
    if len(query) < settings.ADK_MEMORY_AUTO_INJECT_MIN_QUERY_CHARS:
        return
    try:
        response = await memory_service.search_memory(
            app_name=session.app_name,
            user_id=session.user_id,
            query=query[: settings.ADK_MEMORY_AUTO_INJECT_QUERY_CHARS],
        )
    except Exception:  # noqa: BLE001
        return
    memories = list(getattr(response, "memories", None) or [])[
        : settings.ADK_MEMORY_SNIPPET_LIMIT
    ]
    snippets = [
        _entry_text(entry)[: settings.ADK_MEMORY_SNIPPET_CHARS] for entry in memories
    ]
    snippets = [s for s in snippets if s]
    if state is not None:
        state[_MEMORY_AUTO_INJECTED_KEY] = True
    if not snippets or llm_request is None or not hasattr(llm_request, "config"):
        return
    block = "### Recalled memory\n" + "\n".join(f"- {s}" for s in snippets)
    original = getattr(llm_request.config, "system_instruction", "") or ""
    llm_request.config.system_instruction = block + "\n\n" + original
