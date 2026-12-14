"""Self-contained JSON logging for the code-executor service.

The executor image ships without ``src/`` (see ``Dockerfile.executor``), so this
mirrors the structured-JSON shape used by conductor-server without importing
structlog or ``src.logging``.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

_configured = False


class JsonFormatter(logging.Formatter):
    """Emit one JSON object per log line for Datadog / container log scrapers."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": record.getMessage(),
            "service": "code-executor",
        }
        # Extra fields attached via logger.info("msg", extra={...}) — skip
        # stdlib LogRecord builtins.
        for key, value in record.__dict__.items():
            if key.startswith("_") or key in {
                "name",
                "msg",
                "args",
                "levelname",
                "levelno",
                "pathname",
                "filename",
                "module",
                "exc_info",
                "exc_text",
                "stack_info",
                "lineno",
                "funcName",
                "created",
                "msecs",
                "relativeCreated",
                "thread",
                "threadName",
                "processName",
                "process",
                "message",
                "taskName",
            }:
                continue
            payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure root + uvicorn loggers for JSON on stdout. Idempotent."""
    global _configured
    if _configured:
        return

    log_level = getattr(logging, level.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(log_level)

    # Keep uvicorn access/error on stdout as JSON so GCP/Datadog do not tag
    # routine startup lines as severity=ERROR (stderr default).
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.addHandler(handler)
        uv_logger.setLevel(log_level)
        uv_logger.propagate = False

    try:
        from uvicorn.config import LOGGING_CONFIG

        LOGGING_CONFIG["handlers"]["default"]["stream"] = "ext://sys.stdout"
        LOGGING_CONFIG["handlers"]["access"]["stream"] = "ext://sys.stdout"
    except Exception:  # noqa: BLE001 — logging setup must never crash startup
        logging.getLogger("code_executor").warning(
            "failed_to_redirect_uvicorn_handlers_to_stdout",
            exc_info=True,
        )

    _configured = True


def get_logger(name: str = "code_executor") -> logging.Logger:
    """Return a named logger after ensuring JSON logging is configured."""
    from code_executor.settings import settings

    configure_logging(settings.LOG_LEVEL)
    return logging.getLogger(name)
