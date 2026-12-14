"""Shared Supabase client and retry utilities for KB tool modules.

Provides a process-wide singleton Supabase client and an exponential back-off
retry helper used by :mod:`src.tools.xano_kb_supabase_tools`.

Centralising this logic here eliminates the duplicate ``_get_client`` /
``_with_retry`` boilerplate that previously existed in each module.
"""

from __future__ import annotations

import random
import time
from typing import Any

from postgrest.exceptions import APIError as PostgRESTAPIError

from src.config.settings import settings
from src.logging import get_logger
from supabase import Client, create_client

logger = get_logger(__name__)

_client: Client | None = None


def get_supabase_client() -> Client:
    """Return the shared, lazily-initialised Supabase client.

    The client is created once per process and reused across all callers.
    Both ``CORE_AUTOMATION_SUPABASE_URL`` and ``CORE_AUTOMATION_SUPABASE_API_KEY`` must be set; a
    ``ValueError`` is raised at first use if either is missing so that
    misconfiguration surfaces early with a clear message.

    Returns:
        A configured :class:`supabase.Client` instance.

    Raises:
        ValueError: When ``CORE_AUTOMATION_SUPABASE_URL`` or ``CORE_AUTOMATION_SUPABASE_API_KEY`` is unset.

    """
    global _client  # noqa: PLW0603
    if _client is None:
        url = settings.CORE_AUTOMATION_SUPABASE_URL
        key = settings.CORE_AUTOMATION_SUPABASE_API_KEY
        if not url:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_URL must be set for Supabase KB tools."
            )
        if not key:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY must be set for Supabase KB tools."
            )
        _client = create_client(url, key)
    return _client


def supabase_with_retry(call: Any, context: str = "") -> Any:
    """Execute *call* with exponential back-off on transient Supabase errors.

    Retries up to ``settings.SUPABASE_MAX_RETRIES`` times for network errors
    (``OSError``) and non-4xx PostgREST API errors.  4xx errors are re-raised
    immediately since they indicate caller mistakes that will not resolve on
    their own.

    Args:
        call:    Zero-argument callable that performs a Supabase operation and
                 returns its result.
        context: Short description used in the final error message, e.g.
                 ``"xano_search"`` or ``"gorules_search_rules"``.

    Returns:
        The return value of *call* on the first successful attempt.

    Raises:
        PostgRESTAPIError: Immediately for 4xx responses.
        RuntimeError:      After all retry attempts are exhausted.

    """
    max_retries = settings.SUPABASE_MAX_RETRIES
    backoff_base = settings.SUPABASE_BACKOFF_BASE
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return call()
        except PostgRESTAPIError as exc:
            if exc.code and str(exc.code).startswith("4"):
                raise  # 4xx are caller errors — do not retry
            last_error = exc
        except OSError as exc:
            last_error = exc
        if attempt < max_retries:
            jitter = random.uniform(0, backoff_base)  # nosec B311
            time.sleep(backoff_base * (2**attempt) + jitter)
    raise RuntimeError(
        f"Supabase call failed after {max_retries + 1} attempts [{context}]: {last_error}"
    ) from last_error
