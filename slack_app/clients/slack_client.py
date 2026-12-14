"""Slack WebClient factory with an explicit, latency-bounded retry policy.

slack_sdk's default retry policy (``default_retry_handlers()``) only retries
connection errors; a bare 429 raises immediately.  Naively adding the stock
``RateLimitErrorRetryHandler`` is worse in the other direction: it sleeps for
the full ``Retry-After`` value, which on Slack's strictest tiers
(``chat.postMessage``) is routinely 30-60 s — long enough to stall Socket Mode
ack delivery and trigger Slack envelope retries.

The capped handler below honours 429s (so bursty threads still succeed) but
never sleeps longer than ``SLACK_API_RATE_LIMIT_MAX_WAIT_SECONDS``.  Callers
in the event pipeline already degrade gracefully (a missing eyes reaction or
status indicator never fails the run itself).
"""

from __future__ import annotations

import random
import time

from slack_sdk import WebClient
from slack_sdk.http_retry.builtin_handlers import (
    ConnectionErrorRetryHandler,
    RateLimitErrorRetryHandler,
)
from slack_sdk.http_retry.request import HttpRequest
from slack_sdk.http_retry.response import HttpResponse
from slack_sdk.http_retry.state import RetryState

from src.logging import get_logger

from ..settings import settings

logger = get_logger(__name__)

# Explicit per-request ceiling for any single Slack Web API call.  The SDK
# default is also 30 s; pinning it here keeps the dispatch-path latency
# budget auditable instead of implicit.
SLACK_API_TIMEOUT_SECONDS = 30.0


class CappedRateLimitRetryHandler(RateLimitErrorRetryHandler):
    """RateLimitErrorRetryHandler whose honour-``Retry-After`` sleep is capped.

    Slack can ask for 30-60 s+ on rate-limited tiers; blocking a caller that
    long is worse than failing fast and degrading (the run itself continues
    without e.g. the eyes reaction).
    """

    def __init__(
        self,
        max_retry_count: int = 1,
        max_wait_seconds: float | None = None,
    ) -> None:
        super().__init__(max_retry_count=max_retry_count)
        self.max_wait_seconds = (
            max_wait_seconds
            if max_wait_seconds is not None
            else settings.SLACK_API_RATE_LIMIT_MAX_WAIT_SECONDS
        )

    def prepare_for_next_attempt(
        self,
        *,
        state: RetryState,
        request: HttpRequest,
        response: HttpResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        if response is None:
            raise error  # type: ignore[misc]

        state.next_attempt_requested = True
        duration = 1.0 + random.random()  # nosec B311 — jitter only
        for header_name in response.headers.keys():
            if header_name.lower() == "retry-after":
                try:
                    duration = float(response.headers.get(header_name)[0])  # type: ignore[index]
                    duration += random.random()  # nosec B311
                except (TypeError, ValueError, IndexError):
                    duration = 1.0 + random.random()  # nosec B311
                break
        if duration > self.max_wait_seconds:
            logger.warning(
                "slack_api_rate_limit_wait_capped",
                requested_wait_seconds=round(duration, 2),
                max_wait_seconds=self.max_wait_seconds,
            )
            duration = self.max_wait_seconds + random.random()  # nosec B311
        time.sleep(duration)
        state.increment_current_attempt()


def build_web_client(token: str) -> WebClient:
    """Build the bot's WebClient with explicit timeout and capped retries.

    Retry policy per call:
    - connection errors: 1 retry (SDK default behaviour, made explicit)
    - HTTP 429: 1 retry after at most ``SLACK_API_RATE_LIMIT_MAX_WAIT_SECONDS``
    """
    return WebClient(
        token=token,
        timeout=SLACK_API_TIMEOUT_SECONDS,
        retry_handlers=[
            ConnectionErrorRetryHandler(max_retry_count=1),
            CappedRateLimitRetryHandler(max_retry_count=1),
        ],
    )
