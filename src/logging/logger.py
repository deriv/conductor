"""Centralized logging configuration for all agents and orchestrator.

This module provides a unified logging setup used across all agents and the
orchestrator. It supports structured JSON logging via structlog.

Log level is set via the LOG_LEVEL environment variable, defaulting to INFO.

Usage
-----
Entry points (main.py, adk_server.py) call ``configure_logging()`` once.
Every other module obtains a logger with::

    from src.logging import get_logger

    logger = get_logger(__name__)
"""

from __future__ import annotations

import logging
import sys

import structlog

from ..config.settings import settings

_configured = False


def configure_logging() -> None:
    """Configure structlog and the stdlib logging root handler.

    Safe to call multiple times — configuration is applied only on the first
    call and skipped on subsequent calls.
    """
    global _configured
    if _configured:
        return

    log_level = settings.LOG_LEVEL.upper()

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.stdlib.add_log_level,
            # Interpolates %s-style positional args (e.g.
            # ``logger.exception("query failed: %s", exc)``) into the event
            # string. Without this, the literal "%s" is logged and the args
            # are dumped verbatim into a separate "positional_args" field.
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso"),
            # Renders exc_info=True (or an exception tuple) into a real
            # traceback string. Without this, exc_info is emitted as the
            # literal boolean `true` and the traceback is lost.
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=getattr(logging, log_level, logging.INFO),
    )

    # Route warnings.warn() (e.g. google-adk's "[EXPERIMENTAL] feature ..."
    # notices) through the stdlib "py.warnings" logger instead of Python's
    # default stderr writer. GCP's logging agent tags anything written to
    # stderr as severity=ERROR regardless of content, so uncaptured warnings
    # show up as false errors even though they're informational.
    logging.captureWarnings(True)

    # `adk web` (the production entrypoint) builds its own uvicorn.Config with
    # no log_config override, so uvicorn falls back to its packaged default,
    # which sends the "uvicorn"/"uvicorn.error" logger (startup/lifecycle
    # lines like "Uvicorn running on ...") to stderr — again mislabeled
    # severity=ERROR by GCP even though nothing failed. That default is a
    # module-level dict we can safely mutate before uvicorn.Config() reads
    # it, without needing to fork the CLI entrypoint or touch vendored code.
    try:
        from uvicorn.config import LOGGING_CONFIG

        LOGGING_CONFIG["handlers"]["default"]["stream"] = "ext://sys.stdout"
    except ModuleNotFoundError:
        # The lightweight Slack image uses stdlib HTTP, so it has no uvicorn.
        pass
    except Exception as exc:  # noqa: BLE001 — logging setup must never crash startup
        # uvicorn may be absent (e.g. non-server entry points) or a future
        # version may restructure its config dict; either way this is a
        # best-effort cosmetic tweak, not something worth failing startup
        # over. Logged at WARNING (not DEBUG) so the regression — GCP going
        # back to tagging routine uvicorn startup lines as severity=ERROR —
        # is actually visible in production logs at the default log level,
        # not silently invisible unless someone happens to run at DEBUG.
        logging.getLogger(__name__).warning(
            "failed_to_redirect_uvicorn_default_handler_to_stdout", exc_info=exc
        )

    # Suppress noisy third-party loggers
    logging.getLogger("google_adk.google.adk.tools.base_authenticated_tool").setLevel(
        logging.ERROR
    )
    logging.getLogger("fontTools").setLevel(logging.ERROR)
    logging.getLogger("fontTools.subset").setLevel(logging.ERROR)
    logging.getLogger("weasyprint").setLevel(logging.WARNING)
    logging.getLogger("weasyprint.css").setLevel(logging.WARNING)

    # Telemetry SDK visibility (do NOT silence): OTel logs
    # "Queue full, dropping ..." when the Langfuse batch queue saturates, and
    # both SDKs log export failures at ERROR. Pin these to WARNING so span
    # loss is always visible in stdout/Datadog even if root level changes.
    logging.getLogger("opentelemetry").setLevel(logging.WARNING)
    logging.getLogger("langfuse").setLevel(logging.WARNING)

    # Cap LiteLLM's own loggers at WARNING even when the app runs at DEBUG.
    # At DEBUG/INFO LiteLLM dumps the entire ``tools=[...]`` payload (incl. the
    # very large PostHog MCP tool schemas) on every completion, producing
    # multi-MB single-line log records. Those oversized lines crash
    # podman-compose's log printer (UnicodeDecodeError on a multibyte char split
    # across a read-chunk boundary) and bloat ``podman logs``. WARNING keeps
    # genuine LiteLLM problems visible without the per-call schema dumps.
    for _litellm_logger in ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy"):
        logging.getLogger(_litellm_logger).setLevel(logging.WARNING)

    _configured = True


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a named structlog logger.

    Calls ``configure_logging()`` on the first invocation (no-op afterwards),
    then returns ``structlog.get_logger(name)``.

    Args:
        name: Logger name, typically ``__name__`` of the calling module.
              When ``None``, returns the root structlog logger.

    Returns:
        A structlog ``BoundLogger`` instance.

    """
    configure_logging()
    if name:
        return structlog.get_logger(name)
    return structlog.get_logger()


def setup_logger(
    name: str | None = None,
    use_structlog: bool = True,  # noqa: ARG001  # kept for backward compatibility
) -> structlog.stdlib.BoundLogger:
    """Return a structlog logger (backward-compatible alias for ``get_logger``).

    .. deprecated::
        Use ``get_logger(__name__)`` directly. This alias exists only for
        backward compatibility and will be removed in a future version.

    Args:
        name: Logger name. If ``None``, uses the root structlog logger.
        use_structlog: Ignored — always uses structlog. Kept for API compat.

    Returns:
        A structlog ``BoundLogger`` instance.

    """
    return get_logger(name)
