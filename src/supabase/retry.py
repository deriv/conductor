"""Shared Supabase query retry helpers."""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
from postgrest.exceptions import APIError as PostgRESTAPIError

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger("google_adk." + __name__)

# ponytail: no process-wide lock — that queued every SSE session behind one
# PostgREST call. Dedicated pool so tools and DB do not share default to_thread.
# Ceiling: shared sync supabase Client is not thread-safe; upgrade to async
# client or per-request httpx clients if races show up.
_SUPABASE_IO = ThreadPoolExecutor(max_workers=16, thread_name_prefix="supabase-io")

# Exceptions that indicate a transient network/connection failure rather than
# an application-level error — safe to retry with backoff. Covers HTTP/2
# GOAWAY frames (RemoteProtocolError/NetworkError) and per-request timeouts
# that are common under Supabase load. Shared with any module implementing
# its own sync retry loop (e.g. discovery_agent/memory_storage.py,
# src/cron/store.py) so the retryable set never drifts out of sync.
RETRYABLE_NETWORK_EXCEPTIONS: tuple[type[Exception], ...] = (
    OSError,
    httpx.RemoteProtocolError,
    httpx.NetworkError,
    httpx.TimeoutException,
)


def is_non_retryable_postgrest(exc: PostgRESTAPIError) -> bool:
    """Return True for client/integrity errors that will not succeed on retry.

    PostgREST puts Postgres SQLSTATE in ``exc.code`` (e.g. ``23505`` unique
    violation), not an HTTP status. The old ``startswith("4")`` check treated
    ``23505`` as a 5xx and retried a doomed INSERT for seconds.
    """
    code = str(exc.code or "")
    if not code:
        return False
    return code.startswith("4") or code.startswith("23")


async def run_sync_supabase(call: Callable[[], Any]) -> Any:
    """Run a blocking Supabase/httpx call off the event loop.

    Keeps FastAPI/ADK responsive (health, session create, streaming) while
    PostgREST waits — sync ``.execute()`` on the event loop freezes the whole
    server and surfaces as connect timeouts from callers like Slack
    ``ensure_session``.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_SUPABASE_IO, call)


async def _execute_with_retry(call: Callable[[], Any], context: str = "") -> Any:
    """Execute a synchronous Supabase query, retrying on transient server/network errors.

    Retries on:
    - 5xx PostgRESTAPIErrors
    - OSErrors (transient network failures)
    - httpx.RemoteProtocolError / httpx.NetworkError (e.g. HTTP/2 GOAWAY frames sent
      by Supabase when it closes a long-lived connection; httpx opens a fresh
      connection automatically on the next attempt)
    - httpx.TimeoutException (ReadTimeout/ConnectTimeout/WriteTimeout/PoolTimeout).
      Supabase occasionally takes longer than the per-request timeout to respond
      under load; retrying on a new connection typically succeeds.

    Client errors (HTTP 4xx and Postgres 23xxx integrity failures such as
    unique_violation 23505) are re-raised immediately without retrying.
    """
    max_retries = settings.SUPABASE_MAX_RETRIES
    backoff_base = settings.SUPABASE_BACKOFF_BASE
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return await run_sync_supabase(call)
        except PostgRESTAPIError as exc:
            if is_non_retryable_postgrest(exc):
                raise
            last_error = exc
        except RETRYABLE_NETWORK_EXCEPTIONS as exc:
            last_error = exc
        if attempt < max_retries:
            backoff = backoff_base * (2**attempt) + random.uniform(0, backoff_base)  # nosec B311
            logger.warning(
                "supabase: transient error%s on attempt %d/%d — retrying in %.1fs: %s",
                f" [{context}]" if context else "",
                attempt + 1,
                max_retries + 1,
                backoff,
                last_error,
            )
            await asyncio.sleep(backoff)
    ctx = f" [{context}]" if context else ""
    raise RuntimeError(
        f"Supabase call failed after {max_retries + 1} attempts{ctx}: {last_error}"
    ) from last_error


def run_sync_supabase_with_retry(
    call: Callable[[], Any],
    context: str = "",
    max_retries: int = 1,
    backoff_base: float = 0.5,
) -> Any:
    """Synchronous variant of ``_execute_with_retry`` for non-async processes.

    The Slack bot's worker/dispatch threads have no event loop, so they cannot
    use the async helpers above.  Same retryable set (transient 5xx, network
    errors, timeouts), but with a short capped backoff: these calls sit on the
    user-visible pickup path, so retries may add at most a couple of seconds
    before the caller degrades (the run continues; only durable resume is lost).

    Client errors (HTTP 4xx, Postgres 23xxx integrity failures) are re-raised
    immediately without retrying.
    """
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return call()
        except PostgRESTAPIError as exc:
            if is_non_retryable_postgrest(exc):
                raise
            last_error = exc
        except RETRYABLE_NETWORK_EXCEPTIONS as exc:
            last_error = exc
        if attempt < max_retries:
            backoff = backoff_base * (2**attempt) + random.uniform(0, backoff_base)  # nosec B311
            logger.warning(
                "supabase: transient error%s on sync attempt %d/%d — retrying in %.1fs: %s",
                f" [{context}]" if context else "",
                attempt + 1,
                max_retries + 1,
                backoff,
                last_error,
            )
            time.sleep(backoff)
    ctx = f" [{context}]" if context else ""
    raise RuntimeError(
        f"Supabase call failed after {max_retries + 1} attempts{ctx}: {last_error}"
    ) from last_error
