"""Swallow ASGI ``CancelledError`` once the pod is draining.

Uvicorn's ``timeout_graceful_shutdown`` cancels leftover HTTP tasks (SSE
``/run_sse`` especially). Starlette ``BaseHTTPMiddleware`` holds the response
body on an anyio memory stream; cancelling that task raises
``CancelledError: Task cancelled, timeout graceful shutdown exceeded`` with a
nested ``anyio.WouldBlock``, and uvicorn logs it as
``ERROR: Exception in ASGI application``.

Catching inside ``dispatch`` does not help — the exception is in
``body_stream`` *after* dispatch returns. Catching here, as a pure-ASGI
wrapper *outside* every ``BaseHTTPMiddleware``, stops the traceback from
reaching uvicorn. Aborting leftover SSE after 15s is still the intended
handoff so Slack can resume on the new pod.
"""

from __future__ import annotations

import asyncio

from starlette.types import ASGIApp, Receive, Scope, Send

from src.logging import get_logger
from src.shutdown import get_drain_coordinator

logger = get_logger(__name__)


class DrainCancelMiddleware:
    """Outermost user middleware: swallow HTTP cancel only while draining."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap *app* so drain-time HTTP cancels do not surface to uvicorn."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the inner app; swallow ``CancelledError`` iff the drain has begun."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        try:
            await self.app(scope, receive, send)
        except asyncio.CancelledError:
            if get_drain_coordinator().is_draining:
                logger.info("asgi_request_cancelled_during_drain")
                return
            raise
