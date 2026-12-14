"""Shared Supabase client construction with the HTTP/1.1 GOAWAY workaround.

postgrest-py creates its internal ``httpx.Client`` with ``http2=True`` and a
5s default timeout.  Supabase's load balancer sends a GOAWAY frame (HTTP/2
graceful shutdown, error_code=0) after processing a small fixed number of
streams per connection.  httpcore's *synchronous* H2 pool does not
transparently retry a request on a new connection when it receives GOAWAY —
it raises ``RemoteProtocolError`` and the stale connection entry stays in the
pool.  Every subsequent request (retry or not) re-acquires the same dead pool
entry and fails identically, regardless of backoff — this is especially bad
for long-lived singleton clients, since the poisoned connection then breaks
every caller for the remaining lifetime of the process.

HTTP/1.1 has no GOAWAY concept: after any connection error httpcore closes
the bad socket and opens a fresh TCP connection for the next request
automatically, so ``RETRYABLE_NETWORK_EXCEPTIONS``-based retry logic
(``src.supabase.retry``) works as intended.

Originally implemented (and duplicated) as ``_force_http1`` in
``SupabaseSessionService`` and ``SupabaseMemoryService``; use
``create_patched_client`` for any new long-lived Supabase client instead of a
bare ``create_client()``.
"""

from __future__ import annotations

import httpx

from src.config.settings import settings
from src.logging import get_logger
from supabase import Client, create_client

logger = get_logger(__name__)


def create_patched_client(url: str, key: str, timeout: float | None = None) -> Client:
    """Create a Supabase client with its postgrest session downgraded to HTTP/1.1.

    Also replaces postgrest-py's tight 5s default timeout with
    ``settings.SUPABASE_HTTP_TIMEOUT`` (30s), which is too easy to trip under
    normal Supabase load.  Callers on latency-critical paths (e.g. the Slack
    bot's in-flight store) may pass an explicit shorter ``timeout``.
    """
    client = create_client(url, key)
    effective_timeout = (
        timeout if timeout is not None else settings.SUPABASE_HTTP_TIMEOUT
    )
    try:
        old: httpx.Client = client.postgrest.session  # type: ignore[attr-defined]
        client.postgrest.session = httpx.Client(  # type: ignore[attr-defined]
            base_url=str(old.base_url),
            headers=dict(old.headers),
            http2=False,
            follow_redirects=True,
            timeout=httpx.Timeout(effective_timeout),
        )
        old.close()
    except AttributeError as exc:
        logger.warning(
            "supabase_client: could not patch postgrest session to HTTP/1.1 (%s); "
            "HTTP/2 GOAWAY errors may still cause retry failures",
            exc,
        )
    return client
