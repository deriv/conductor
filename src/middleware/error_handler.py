"""Centralized FastAPI exception handler.

Registers a catch-all handler that:
- Returns generic, opaque messages to the client (no ``str(e)`` leakage).
- Logs the full exception detail server-side for diagnostics.
- Handles ``HTTPException`` transparently (status code is preserved;
  ``detail`` is only forwarded for 4xx client errors where the message is
  intentional, e.g. validation failures, not-found, etc.).

Usage
-----
    from src.middleware.error_handler import register_error_handlers
    register_error_handlers(app)
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.logging import get_logger

logger = get_logger(__name__)


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Handle FastAPI / Starlette HTTPException."""
    http_exc = exc  # type: ignore[assignment]
    status_code: int = getattr(http_exc, "status_code", 500)
    detail = getattr(http_exc, "detail", None)

    if status_code >= 500:
        logger.error(
            f"[ErrorHandler] HTTP {status_code} on {request.method} {request.url.path}: {detail}",
            exc_info=exc,
        )
        return JSONResponse(
            status_code=status_code,
            content={"error": "An unexpected error occurred. Please try again later."},
        )

    # For 4xx, the detail is intentional (validation messages, not-found, etc.)
    return JSONResponse(
        status_code=status_code,
        content={"error": detail or "Request error"},
    )


async def _generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all handler for unhandled exceptions.

    Logs full traceback server-side; returns an opaque 500 to the client so
    internal implementation details are never exposed.
    """
    logger.error(
        f"[ErrorHandler] Unhandled exception on {request.method} {request.url.path}",
        exc_info=exc,
    )
    return JSONResponse(
        status_code=500,
        content={"error": "An unexpected error occurred. Please try again later."},
    )


def register_error_handlers(app: FastAPI) -> None:
    """Attach the centralized error handlers to *app*."""
    app.add_exception_handler(HTTPException, _http_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, _generic_exception_handler)
    logger.info("errorhandler_centralized_error_handlers_registered")
