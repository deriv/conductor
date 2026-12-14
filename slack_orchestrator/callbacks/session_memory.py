"""Auto-save session events to ADK long-term memory after each agent turn.

The save runs as a background task so the agent run — and with it the
``/run_sse`` stream that the Slack bot waits on before posting the final
reply — finishes as soon as the last event is emitted, instead of blocking
stream close on Supabase memory indexing + embedding writes.

Ordering guarantees that replace the old "await the save in after_agent":

- Saves for the same session are serialized by ``SupabaseMemoryService``'s
  per-session lock, and every save re-reads ``storage_messages`` fresh, so a
  later save never loses rows to an earlier one.
- :func:`await_pending_memory_save` (wired as a ``before_agent_callback`` via
  ``wrap_memory_before_agent_callback``) blocks the next turn of the same
  session until the previous turn's save has finished, so ``load_memory``
  always sees the prior turn.
- :func:`drain_pending_saves` is awaited from the adk_server lifespan
  shutdown so a deploy does not drop in-flight saves.
"""

from __future__ import annotations

import asyncio
from typing import Any

from src.logging import get_logger

logger = get_logger(__name__)

# Latest pending save per session ("app_name:user_id:session_id") plus every
# in-flight save (for shutdown draining). Tasks remove themselves on
# completion, so both structures stay bounded.
_pending_by_session: dict[str, asyncio.Task] = {}
_all_pending: set[asyncio.Task] = set()


def _session_key(session: Any) -> str:  # noqa: ANN401
    return f"{session.app_name}:{session.user_id}:{session.id}"


async def _run_save(key: str, memory_service: Any, session: Any) -> None:
    task = asyncio.current_task()
    try:
        await memory_service.add_session_to_memory(session=session)
    except Exception as exc:  # noqa: BLE001
        logger.warning("save_session_to_memory_failed", error=str(exc))
    finally:
        _all_pending.discard(task)
        # A newer save for the same session may already have replaced this
        # entry; only pop when it still points at this task.
        if _pending_by_session.get(key) is task:
            _pending_by_session.pop(key, None)


def save_session_to_memory_callback(callback_context: Any) -> None:  # noqa: ANN401
    """Schedule the post-turn memory save in the background; return at once.

    Scheduling (instead of awaiting) is what lets the run finish — and the
    SSE stream close — right after the final event, so the Slack bot posts
    the final reply without waiting for memory indexing. The next turn's
    ordering is enforced by :func:`await_pending_memory_save`, not by
    blocking here.
    """
    invocation = callback_context._invocation_context  # noqa: SLF001
    memory_service = invocation.memory_service
    if memory_service is None:
        return None
    session = invocation.session
    key = _session_key(session)
    try:
        task = asyncio.create_task(_run_save(key, memory_service, session))
    except Exception as exc:  # noqa: BLE001
        logger.warning("save_session_to_memory_schedule_failed", error=str(exc))
        return None
    _pending_by_session[key] = task
    _all_pending.add(task)
    return None


async def await_pending_memory_save(callback_context: Any) -> None:  # noqa: ANN401
    """Before-agent hook: wait for this session's previous background save.

    ``_run_save`` catches every exception, so awaiting the task never raises.
    """
    invocation = callback_context._invocation_context  # noqa: SLF001
    task = _pending_by_session.get(_session_key(invocation.session))
    if task is not None:
        await task


async def drain_pending_saves(timeout: float = 30.0) -> None:
    """Await all in-flight background saves (server shutdown); cancel stragglers."""
    pending = list(_all_pending)
    if not pending:
        return
    logger.info("draining_pending_memory_saves", count=len(pending))
    _done, not_done = await asyncio.wait(pending, timeout=timeout)
    if not_done:
        logger.warning(
            "pending_memory_saves_timed_out",
            count=len(not_done),
            timeout_seconds=timeout,
        )
        for task in not_done:
            task.cancel()
