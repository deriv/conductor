"""Shared slowapi rate-limiter instance and helper for FastAPI apps.

Usage
-----
In an app module:

    from src.middleware.rate_limiter import limiter, add_rate_limit_middleware

    app = FastAPI(...)
    add_rate_limit_middleware(app)

On a route:

    from src.middleware.rate_limiter import limiter

    @app.post("/run_sse")
    @limiter.limit("30/minute")
    async def run_sse_endpoint(request: Request):
        ...

The limit strings follow the `limits` library syntax: e.g. "30/minute",
"100/hour", "5/second".  Multiple limits can be combined by chaining the
decorator:

    @limiter.limit("5/second")
    @limiter.limit("100/minute")

Keys are per-user-email when available (derived from `request.state.user_email`
set by AuthorizationMiddleware), falling back to client IP.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from slowapi import Limiter, _rate_limit_exceeded_handler  # type: ignore[import]
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware  # type: ignore[import]

from src.logging import get_logger

logger = get_logger(__name__)


def _key_func(request: Request) -> str:
    """Rate-limit key: authenticated user email when available, else client IP."""
    user_email: str | None = getattr(request.state, "user_email", None)
    if user_email:
        return user_email

    # Deliberately not reading X-Forwarded-For here: any client can forge it
    # and rotate rate-limit buckets. Uvicorn's proxy-header support already
    # rewrites request.client from X-Forwarded-For, but only for proxies listed
    # in FORWARDED_ALLOW_IPS (default 127.0.0.1) — set that to your ingress or
    # load balancer addresses when running behind one.
    client = request.client
    return client.host if client else "unknown"


limiter: Limiter = Limiter(key_func=_key_func, default_limits=[])


def add_rate_limit_middleware(app: FastAPI) -> None:
    """Attach the SlowAPI middleware and exception handler to *app*."""
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]
    app.add_middleware(SlowAPIMiddleware)
    logger.info("ratelimit_slowapi_middleware_registered")
