"""Centralized telemetry initialization for all agents and orchestrator.

This module provides a unified telemetry setup that initializes Langfuse
and Google ADK instrumentation for all agents. It is used across all agents
and the orchestrator.

Telemetry is controlled via the ENABLE_LANGFUSE environment variable.

Performance notes
-----------------
* ``langfuse.auth_check()`` is a blocking network call. It runs on a bounded
  daemon thread (``LANGFUSE_AUTH_CHECK_TIMEOUT_SECONDS``) so a slow or
  unreachable Langfuse endpoint delays nothing beyond the timeout and simply
  disables telemetry instead of stalling pod startup.
* Batch-export behaviour (flush size/interval, per-export HTTP timeout) is
  bounded via env ``setdefault`` before the client is created, capping how
  much span payload can accumulate in memory when ingestion is slow.
* ``LANGFUSE_HIDE_INPUT_MESSAGES`` / ``LANGFUSE_HIDE_OUTPUT_MESSAGES`` drop
  heavy prompt/completion attributes from ADK spans — the largest agent-side
  Langfuse cost on big contexts — while keeping counts and metadata.
* ``src/`` is shared code copied into several images with different
  dependency sets (e.g. the lightweight slack_app image has its own lockfile
  without ``langfuse``). The SDK import is therefore tolerant: when the
  package is absent, telemetry disables itself instead of crashing the
  process at import time — mirroring how ``src.llm.langfuse_tracing`` treats
  the SDK as a runtime-conditional import.
"""

from __future__ import annotations

import os
import threading
from time import perf_counter
from typing import Any

try:
    from langfuse import get_client
    from openinference.instrumentation.google_adk import GoogleADKInstrumentor

    _LANGFUSE_SDK_AVAILABLE = True
except ImportError:  # pragma: no cover — depends on the image's dep set
    # Keep the names patchable (tests patch these module attributes); None
    # is never dereferenced because initialize_telemetry() returns early
    # when the SDK is unavailable.
    get_client = None  # type: ignore[assignment]
    GoogleADKInstrumentor = None  # type: ignore[assignment]
    _LANGFUSE_SDK_AVAILABLE = False

from src.logging import get_logger

from .config.settings import settings

logger = get_logger(__name__)

_initialized = False
_init_lock = threading.Lock()
_telemetry_active = False


def telemetry_active() -> bool:
    """Whether Langfuse telemetry initialized successfully this process.

    Callers creating spans agent-side (e.g. ``src.llm.langfuse_tracing``)
    must check this first: it is only True after a successful auth check and
    instrumentation, so no span work happens when Langfuse is disabled,
    unreachable, or misconfigured.
    """
    return _telemetry_active


def _apply_export_env_defaults() -> None:
    """Bound Langfuse batch export via env ``setdefault`` (explicit env wins).

    The Langfuse v3 client reads these at construction; ``get_client()`` is
    called after this function so the defaults always apply. A full span
    queue drops spans (no request-path blocking), so smaller bounds trade
    trace loss for bounded memory/CPU when the ingestion endpoint is slow.
    """
    defaults = {
        "LANGFUSE_FLUSH_AT": str(settings.LANGFUSE_FLUSH_AT),
        "LANGFUSE_FLUSH_INTERVAL": str(settings.LANGFUSE_FLUSH_INTERVAL_SECONDS),
        "LANGFUSE_TIMEOUT": str(settings.LANGFUSE_EXPORT_TIMEOUT_SECONDS),
    }
    for key, value in defaults.items():
        os.environ.setdefault(key, value)


def _mirror_credentials_to_env() -> None:
    """Mirror Langfuse credentials from settings into ``os.environ``.

    The Langfuse v3 SDK's ``get_client()`` only reads process env vars, but
    this project also loads configuration from a ``.env`` file via pydantic —
    which does NOT export back to ``os.environ``. Without this mirror, keys
    present only in ``.env`` (the documented local-dev pattern) are invisible
    to the SDK and telemetry silently disables; likewise the settings-side
    ``LANGFUSE_BASE_URL`` default would never reach the SDK, whose own
    default host differs. Explicit env vars always win (``setdefault``).
    """
    credentials = {
        "LANGFUSE_PUBLIC_KEY": settings.LANGFUSE_PUBLIC_KEY,
        "LANGFUSE_SECRET_KEY": settings.LANGFUSE_SECRET_KEY,
        "LANGFUSE_BASE_URL": settings.LANGFUSE_BASE_URL,
        # Tags every trace with the deployment environment ("production" in
        # the prod k8s env block) so Langfuse alerts/dashboards can filter
        # on it; without this, traces land in the SDK's "default"
        # environment and environment-scoped alerts never match.
        "LANGFUSE_TRACING_ENVIRONMENT": settings.ENVIRONMENT,
    }
    for key, value in credentials.items():
        if value:
            os.environ.setdefault(key, value)


def _auth_check_with_timeout(
    langfuse_client: Any, timeout_seconds: float
) -> bool | None:
    """Run ``langfuse.auth_check()`` bounded by *timeout_seconds*.

    Returns True/False from the check, or None when the check did not finish
    in time. The check runs on a daemon thread so a hung HTTP call can never
    block the caller past the timeout; the abandoned thread exits on its own
    once the underlying request eventually returns.
    """
    result: dict[str, bool] = {}
    failure: dict[str, Exception] = {}

    def _run() -> None:
        try:
            result["ok"] = bool(langfuse_client.auth_check())
        except Exception as exc:  # pylint: disable=broad-except
            failure["exc"] = exc

    thread = threading.Thread(target=_run, name="langfuse-auth-check", daemon=True)
    thread.start()
    thread.join(timeout_seconds)
    if thread.is_alive():
        # The daemon thread keeps running (and holding langfuse_client plus
        # the closure dicts) until the hung request eventually returns. Log
        # it so a pattern of unreachable-endpoint zombies is observable
        # instead of silently accumulating on long-lived pods (CWE-404).
        logger.warning(
            "langfuse_auth_check_abandoned_thread",
            thread=thread.name,
            timeout_seconds=timeout_seconds,
        )
        return None
    if "exc" in failure:
        raise failure["exc"]
    return result.get("ok", False)


def _instrument_kwargs() -> dict[str, Any]:
    """Return ``GoogleADKInstrumentor.instrument`` kwargs from settings.

    Only builds a ``TraceConfig`` when message hiding is requested; ``None``
    values fall through to the ``OPENINFERENCE_HIDE_*`` env vars so explicit
    environment configuration keeps working.
    """
    if not (
        settings.LANGFUSE_HIDE_INPUT_MESSAGES or settings.LANGFUSE_HIDE_OUTPUT_MESSAGES
    ):
        return {}
    from openinference.instrumentation import (  # noqa: PLC0415 — optional path
        TraceConfig,
    )

    return {
        "config": TraceConfig(
            hide_input_messages=(
                True if settings.LANGFUSE_HIDE_INPUT_MESSAGES else None
            ),
            hide_output_messages=(
                True if settings.LANGFUSE_HIDE_OUTPUT_MESSAGES else None
            ),
        )
    }


def _flush_with_timeout() -> None:
    """Bounded best-effort Langfuse flush for graceful shutdown.

    Registered as a drain hook after successful init so the final queued
    batch isn't lost during deploys. Runs ``flush()`` on a daemon thread so
    a hung endpoint can never extend pod termination past
    ``LANGFUSE_SHUTDOWN_FLUSH_TIMEOUT_SECONDS``.
    """
    timeout = settings.LANGFUSE_SHUTDOWN_FLUSH_TIMEOUT_SECONDS
    if timeout <= 0:
        return
    failure: dict[str, Exception] = {}

    def _run() -> None:
        try:
            get_client().flush()
        except Exception as exc:  # pylint: disable=broad-except
            failure["exc"] = exc

    thread = threading.Thread(target=_run, name="langfuse-shutdown-flush", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        logger.warning(
            "langfuse_shutdown_flush_timed_out",
            timeout_seconds=timeout,
        )
    elif "exc" in failure:
        logger.warning("langfuse_shutdown_flush_failed", error=str(failure["exc"]))
    else:
        logger.info("langfuse_shutdown_flush_completed")


def _register_shutdown_flush() -> None:
    """Register the bounded flush with the drain coordinator, if present.

    Deferred import: ``src.shutdown`` pulls in uvicorn, which lightweight
    entry points (scripts, evals) should not pay for when they merely import
    an agent module. If no coordinator exists (non-server process), the
    flush is simply skipped — Langfuse's own atexit flush still applies.
    """
    try:
        from src.shutdown import get_drain_coordinator  # noqa: PLC0415

        get_drain_coordinator().register("langfuse-flush", _flush_with_timeout)
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug("langfuse_shutdown_hook_registration_skipped", error=str(exc))


def initialize_telemetry() -> None:
    """Initialize Langfuse telemetry and Google ADK instrumentation.

    This function:
    - Checks if telemetry is enabled via ENABLE_LANGFUSE setting
    - Applies bounded batch-export env defaults before creating the client
    - Authenticates with a hard timeout so startup is never stalled
    - Instruments Google ADK for observability
    - Handles errors gracefully, disabling telemetry on failure

    The function is idempotent - it can be called multiple times safely.
    """
    global _initialized  # noqa: PLW0603 — module-level one-shot guard
    # The check-and-set must be atomic: two threads importing concurrently
    # could otherwise both pass the guard and call instrument() twice,
    # producing duplicate spans or corrupted hooks (CWE-362).
    with _init_lock:
        if _initialized:
            return
        _initialized = True

    if not settings.ENABLE_LANGFUSE:
        logger.info("langfuse_is_disabled_telemetry_disabled")
        return

    if not _LANGFUSE_SDK_AVAILABLE:
        logger.warning(
            "langfuse_sdk_not_installed_telemetry_disabled",
            enable_langfuse=settings.ENABLE_LANGFUSE,
        )
        return

    started = perf_counter()
    logger.info("initializing_langfuse")
    try:
        _mirror_credentials_to_env()
        _apply_export_env_defaults()
        langfuse = get_client()
        auth = _auth_check_with_timeout(
            langfuse, settings.LANGFUSE_AUTH_CHECK_TIMEOUT_SECONDS
        )
        if auth is None:
            logger.warning(
                "langfuse_auth_check_timed_out_telemetry_disabled",
                timeout_seconds=settings.LANGFUSE_AUTH_CHECK_TIMEOUT_SECONDS,
                duration_ms=round((perf_counter() - started) * 1000, 1),
            )
            return
        if not auth:
            logger.warning("langfuse_authentication_failed_telemetry_disabled")
            return
        logger.info(
            "langfuse_client_authenticated_successfully",
            duration_ms=round((perf_counter() - started) * 1000, 1),
        )
        GoogleADKInstrumentor().instrument(**_instrument_kwargs())
        logger.info(
            "google_adk_instrumentation_initialized_successfully",
            duration_ms=round((perf_counter() - started) * 1000, 1),
            hide_input_messages=settings.LANGFUSE_HIDE_INPUT_MESSAGES,
            hide_output_messages=settings.LANGFUSE_HIDE_OUTPUT_MESSAGES,
            flush_at=settings.LANGFUSE_FLUSH_AT,
            flush_interval_seconds=settings.LANGFUSE_FLUSH_INTERVAL_SECONDS,
            export_timeout_seconds=settings.LANGFUSE_EXPORT_TIMEOUT_SECONDS,
        )
        global _telemetry_active  # noqa: PLW0603 — one-way flag
        _telemetry_active = True
        _register_shutdown_flush()
    except Exception as e:  # pylint: disable=broad-except
        logger.warning("failed_to_initialize_langfuse_telemetry_disabled", error=str(e))


# Initialize telemetry on module import
initialize_telemetry()
