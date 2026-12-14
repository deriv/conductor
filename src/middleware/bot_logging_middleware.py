"""Middleware for bot logging and monitoring."""

import time
from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from ..config import settings
from ..logging import setup_logger
from ..logging.bot_logger import BotLogData, bot_logger

logger = setup_logger()


class BotLoggingMiddleware(BaseHTTPMiddleware):
    """Middleware to log AI bot requests and responses to Supabase."""

    def __init__(
        self,
        app: ASGIApp,
        bot_id: str | None = None,
        environment: str | None = None,
    ) -> None:
        """Initialize BotLoggingMiddleware."""
        super().__init__(app)
        self.bot_id = bot_id or settings.BOT_ID
        self.environment = environment or settings.BOT_ENVIRONMENT

    async def dispatch(
        self,
        request: Request,
        call_next: Callable,
    ) -> Response:
        """Process each request and log to Supabase."""
        if request.url.path in ["/health", "/healthz", "/metrics"]:
            return await call_next(request)

        request_timestamp = datetime.now(UTC)
        start_time = time.time()

        user_message = None
        try:
            if request.method == "POST":
                body = await request.body()
                if body:
                    try:
                        import json

                        body_json = json.loads(body.decode())
                        user_message = (
                            body_json.get("message")
                            or body_json.get("prompt")
                            or body_json.get("query")
                            or str(body_json)[:500]
                        )
                    except Exception:
                        user_message = body.decode()[:500]
        except Exception as e:
            logger.debug(f"Could not extract request body: {e}")

        response = await call_next(request)

        response_timestamp = datetime.now(UTC)
        duration = time.time() - start_time

        user_id = (
            request.headers.get("x-user-id")
            or request.headers.get("user-id")
            or request.client.host
            if request.client
            else "unknown"
        )

        channel_id = request.headers.get("x-channel-id")
        thread_id = request.headers.get("x-thread-id")

        try:
            log_data = BotLogData(
                ai_bot_id=self.bot_id,
                user_id=user_id,
                request_timestamp=request_timestamp,
                response_timestamp=response_timestamp,
                type_of_bot="Process Automation",
                channel_id=channel_id,
                thread_id=thread_id,
                user_message=user_message,
                system_prompt=f"Request: {request.method} {request.url.path}",
                duration=duration,
                environment=self.environment,
            )
            await bot_logger.insert_bot_log(log_data)
        except Exception as e:
            logger.error(f"Failed to log bot activity: {e}")

        return response
