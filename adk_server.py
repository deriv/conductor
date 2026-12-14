"""Custom ADK server that extracts authorization context from HTTP payload.

This script wraps the Google ADK api_server functionality and adds support for
extracting authorization context from HTTP requests and setting it in the session store
before processing agent requests.
"""

import asyncio
import base64
import gc
import importlib
import json
import os
import re
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from google.adk.runners import Runner
from google.adk.sessions import BaseSessionService, InMemorySessionService
from google.genai import types
from slack_sdk import WebClient as SlackWebClient

from core_brain.lifecycle import (
    shutdown_core_brain_listener,
    startup_core_brain_listener,
)
from slack_orchestrator.agent import clone_orchestrator_for_run
from slack_orchestrator.callbacks import set_authorization_context
from src.adk.auth_context import derive_auth_context_from_request
from src.adk.bounded_artifact_service import BoundedInMemoryArtifactService
from src.adk.runtime import default_run_config, wrap_app
from src.auth import (
    INTERNAL_SERVICE_TOKEN_HEADER,
    require_internal_service_token_configured,
    validate_internal_service_token,
)
from src.ci_browser_jobs.poller import CiBrowserJobPoller
from src.ci_browser_jobs.store import CiBrowserJobStore
from src.config.settings import settings
from src.cron import tools as cron_tools
from src.cron.runner import CronJobRunner
from src.cron.scheduler import CronSchedulerService
from src.cron.store import CronJobStore
from src.logging import (
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
)
from src.memory.supabase import SupabaseMemoryService
from src.middleware import (
    AuthorizationMiddleware,
    BotLoggingMiddleware,
    DrainCancelMiddleware,
    add_rate_limit_middleware,
    limiter,
    register_error_handlers,
)
from src.plugins.anthropic_error_handler import AnthropicErrorHandlerPlugin
from src.plugins.authorization_context import AuthorizationContextPlugin
from src.plugins.context_summarization import ContextSummarizationPlugin
from src.plugins.llm_usage_ledger import LlmUsageLedgerPlugin
from src.plugins.reflect_and_retry import ReflectAndRetryPlugin
from src.plugins.session_workspace import SessionWorkspacePlugin
from src.plugins.testmu_media import TestMuMediaPlugin
from src.plugins.tool_error_handler import ToolErrorHandlerPlugin
from src.resume import RESUME_CONTINUE_TEXT, continue_content, session_is_resumable
from src.routes.core_brain_internal import router as core_brain_internal_router
from src.routes.cron import register_cron_routes
from src.routes.health_internal import router as health_internal_router
from src.routes.slack_access_request_internal import (
    router as slack_access_request_internal_router,
)
from src.routes.slack_feedback_internal import (
    router as slack_feedback_internal_router,
)
from src.routes.slack_proactive_internal import (
    router as slack_proactive_internal_router,
)
from src.session.supabase import SupabaseSessionService
from src.shutdown import GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS, get_drain_coordinator
from src.tools.async_offload import install_function_tool_offload
from src.utils.lazy_agent_registry import LazyAgentRegistry
from src.utils.session_workspace import (
    bind_session_workspace,
    release_session_workspace,
    start_reaper,
)
from src.utils.signed_url import verify_media_url_sig

install_function_tool_offload()
configure_logging()
logger = get_logger(__name__)

# MED-2: Only alphanumerics plus safe punctuation; length-bounded to prevent
# oversized values from propagating into session storage or log lines.
_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9._\-]{1,128}$")


def _extract_user_message_text(new_message_data: dict) -> str:
    """Join text parts from the current user turn for tool-side requestee inference."""
    parts: list[str] = []
    for part_data in new_message_data.get("parts", []):
        if isinstance(part_data, dict):
            text = part_data.get("text")
            if isinstance(text, str) and text.strip():
                parts.append(text)
    return "\n".join(parts)


# Re-export for tests that imported the previous module-level constant.
_RESUME_CONTINUE_TEXT = RESUME_CONTINUE_TEXT


def _is_resume_session(body: dict) -> bool:
    """True only for an explicit JSON boolean, not a truthy string."""
    return body.get("resumeSession") is True


_usable_resume_session = session_is_resumable


def _content_from_new_message_data(new_message_data: object) -> types.Content:
    """Convert a /run_sse newMessage payload into ADK Content."""
    if isinstance(new_message_data, dict):
        parts = []
        for part_data in new_message_data.get("parts", []):
            if isinstance(part_data, dict):
                if "text" in part_data:
                    parts.append(types.Part(text=part_data["text"]))
                elif "inline_data" in part_data:
                    inline = dict(part_data["inline_data"])
                    # The Slackbot sends image data as base64-encoded strings over
                    # JSON.  types.Blob expects raw bytes for the `data` field, so
                    # we decode here if necessary.
                    raw_data = inline.get("data")
                    if isinstance(raw_data, str):
                        try:
                            inline["data"] = base64.b64decode(raw_data)
                        except Exception:
                            logger.warning(
                                "received_invalid_base64_inline_data_skipping_part"
                            )
                            continue
                    parts.append(types.Part(inline_data=types.Blob(**inline)))
                elif "file_data" in part_data:
                    parts.append(
                        types.Part(file_data=types.FileData(**part_data["file_data"]))
                    )
        return types.Content(
            role=new_message_data.get("role", "user"),
            parts=parts,
        )
    return types.Content(
        role="user",
        parts=[types.Part(text=str(new_message_data))],
    )


def _run_message_from_body(body: dict) -> types.Content:
    """Choose the ADK user Content for this /run_sse request.

    A resume must not replay client newMessage parts (duplicate tool side
    effects). A normal run uses newMessage as a new user turn.
    """
    if _is_resume_session(body):
        return continue_content()
    return _content_from_new_message_data(body.get("newMessage", {}))


# Exception type names (LiteLLM/OpenAI-compatible) that indicate the request
# itself was rejected by the model provider, as opposed to a context-window or
# transient-availability failure. Matched by name (not isinstance) so this
# doesn't need a hard dependency on litellm's exception hierarchy.
_PROVIDER_REJECTED_EXCEPTION_TYPES = frozenset(
    {
        "BadRequestError",
        "InvalidRequestError",
        "APIStatusError",
        "ContentPolicyViolationError",
    }
)
_PROVIDER_UNAVAILABLE_EXCEPTION_TYPES = frozenset(
    {
        "RateLimitError",
        "ServiceUnavailableError",
        "APIConnectionError",
        "APITimeoutError",
        "Timeout",
        "InternalServerError",
    }
)


def _categorize_run_exception(exc: Exception) -> str:
    """Classify a failed agent run so SSE consumers can show an accurate message.

    Best-effort heuristic based on exception type/message. Surfaced to the
    client (Slack app, cron runner) via the ``AGENT_RUN_FAILED`` frame so the
    user-facing fallback text stops guessing "output token limit" for every
    failure that ends a run with no visible text.
    """
    from src.browser.context_overflow import (  # noqa: PLC0415
        is_likely_context_overflow_error,
    )

    exc_str = str(exc)
    exc_type = type(exc).__name__
    if is_likely_context_overflow_error(exc_str):
        return "context_length"
    if exc_type in _PROVIDER_REJECTED_EXCEPTION_TYPES:
        return "provider_rejected"
    if exc_type in _PROVIDER_UNAVAILABLE_EXCEPTION_TYPES:
        return "provider_unavailable"
    return "unknown"


def _make_cron_agent_loader(agent_id: str, import_path: str):
    """Return a loader importing ``module:attr`` for *agent_id* on first use.

    Kept at module level (not a closure inside the registry loop) so the
    registry holds one small callable per agent instead of the imported
    module graph.
    """

    def _load():
        module_name, attr = import_path.rsplit(":", 1)
        try:
            module = importlib.import_module(module_name)
            return getattr(module, attr)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                f"adk_server: failed to load cron agent '{agent_id}' from '{import_path}': {exc}. "
                "This agent will be unavailable for scheduled jobs."
            )
            raise

    return _load


def _build_cron_agent_registry() -> dict:
    """Build the agent registry for the cron scheduler from settings.

    The registry is lazy: allowlist validation (CRON_ALLOWED_AGENT_IDS,
    MED-5 module prefixes) still happens up front, but the heavy module
    import is deferred to the first job that actually uses each agent.
    Importing ~17 agent trees at startup is the pod's dominant fixed RSS
    cost — most of them fire for only a few minutes per day.
    """
    registry = LazyAgentRegistry()
    allowed = set(settings.cron_allowed_agent_ids)
    # MED-5: Module prefix allowlist — configurable via CRON_ALLOWED_MODULE_PREFIXES env var.
    allowed_prefixes = settings.cron_allowed_module_prefixes
    for agent_id, import_path in settings.CRON_AGENT_MODULES.items():
        if agent_id not in allowed:
            continue
        try:
            module_name = import_path.rsplit(":", 1)[0]
        except Exception:  # noqa: BLE001
            logger.error(
                f"adk_server: malformed import path '{import_path}' for cron agent "
                f"'{agent_id}' — expected 'module:attr'"
            )
            continue
        # MED-5: Reject modules outside the allowlist before registering them.
        if not any(module_name.startswith(p) for p in allowed_prefixes):
            logger.error(
                f"adk_server: refusing to load '{agent_id}' from '{module_name}' "
                "— not in allowed module prefix list"
            )
            continue
        registry.register(
            agent_id,
            _make_cron_agent_loader(agent_id, import_path),
            fail_loud=False,
        )
    return registry


def _build_ci_browser_agent_registry() -> dict:
    """Cron registry plus CI-lean spec_agent / spec_coder_agent clones."""
    from src.utils.spec_ci_unattended import (  # noqa: PLC0415
        overlay_unattended_spec_agents,
    )

    return overlay_unattended_spec_agents(_build_cron_agent_registry())


# Stateless plugins — created once and reused across all SSE requests.
_error_handler_plugin = AnthropicErrorHandlerPlugin()
_session_workspace_plugin = SessionWorkspacePlugin()
_authorization_context_plugin = AuthorizationContextPlugin()
# ReflectAndRetry before ToolErrorHandler: first non-None on_tool_error wins.
_reflect_and_retry_plugin = ReflectAndRetryPlugin(
    max_retries=settings.REFLECT_AND_RETRY_MAX_RETRIES,
)
_tool_error_handler_plugin = ToolErrorHandlerPlugin()
_context_summarization_plugin = ContextSummarizationPlugin()
_llm_usage_ledger_plugin = LlmUsageLedgerPlugin()
_testmu_media_plugin = TestMuMediaPlugin()
# Match Slack bot stream cap so conductor-server does not accept more concurrent
# agent runs than the client can queue (prevents CPU thrashing on one pod).
_run_sse_semaphore = asyncio.Semaphore(settings.ADK_STREAM_MAX_CONNECTIONS)
# Shared across /run_sse so screenshots survive resume onto a new Runner.
_artifact_service = BoundedInMemoryArtifactService()


def require_dev_auth_disabled() -> None:
    """Refuse to serve with authorization loosened for local development.

    ``ADK_WEB_DEV_AUTH`` turns every missing authorization context into full
    write access. It is meant only for the local ``adk web`` UI; ``.env`` is
    also loaded here, so fail loudly if it leaks into the server's config.
    """
    if settings.ADK_WEB_DEV_AUTH:
        raise RuntimeError(
            "adk_server: ADK_WEB_DEV_AUTH must not be enabled on adk-server. It "
            "is for the local `adk web` UI only; remove it from .env."
        )
    if not settings.AUTHZ_STRICT_MODE:
        raise RuntimeError(
            "adk_server: AUTHZ_STRICT_MODE=false lets write tools run without an "
            "authorization context. It is for unit tests only; remove it from .env "
            "(use ADK_WEB_DEV_AUTH=true on the local `adk web` UI instead)."
        )


# Module-level singletons — populated inside lifespan so the event loop is running.
_cron_job_store: CronJobStore | None = None
_cron_scheduler: CronSchedulerService | None = None
_ci_browser_job_poller: CiBrowserJobPoller | None = None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Start the cron scheduler on startup and stop it on shutdown."""
    global _cron_job_store, _cron_scheduler, _ci_browser_job_poller  # noqa: PLW0603

    require_internal_service_token_configured("adk_server")
    require_dev_auth_disabled()
    session_svc = get_session_service()

    # Every background singleton started below is registered with the drain
    # coordinator as it comes up, so SIGTERM stops it immediately instead of
    # waiting for uvicorn's HTTP connection drain to finish first. See
    # src/shutdown.py for why that distinction matters during a rolling deploy.
    drain = get_drain_coordinator()
    drain.reset()
    drain.bind_loop(asyncio.get_running_loop())

    # Same process as Slack /run_sse and delegated agents (e.g. Core Brain tools).
    startup_core_brain_listener()
    drain.register("core_brain_listener", shutdown_core_brain_listener)

    from src.agents.org_skills_sync import (  # noqa: PLC0415
        start_org_skills_background_sync,
        stop_org_skills_background_sync,
    )

    # Registered before start() so a partially-started syncer is still stopped
    # if start() raises; the stop is a no-op when nothing ever started.
    drain.register("org_skills_sync", stop_org_skills_background_sync)
    try:
        start_org_skills_background_sync()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "adk_server_org_skills_background_sync_unavailable",
            error=str(exc),
        )

    # Import and start together inside one try/except: an import-time failure
    # (e.g. a transitive dependency or settings-validation error) must be as
    # non-fatal to server startup as a start() failure, not bypass the guard
    # and take the whole server down. The stop hook is registered between the
    # two so an import failure registers nothing, while a start() failure still
    # leaves the syncer drainable — calling its stop is a no-op when no listener
    # was ever started.
    try:
        from src.agents.business_context_sync import (  # noqa: PLC0415
            start_business_context_background_sync,
            stop_business_context_background_sync,
        )

        drain.register("business_context_sync", stop_business_context_background_sync)
        start_business_context_background_sync()
    except Exception as exc:  # noqa: BLE001
        # logger.exception (not .warning): this guard is meant to catch an
        # *expected* class of failure (missing credentials, sync disabled),
        # but also silently absorbs an unexpected programming error (e.g. a
        # bad refactor) into a single log line — capture the traceback so
        # that case stays debuggable.
        logger.exception(
            "adk_server_business_context_background_sync_unavailable",
            error=str(exc),
        )

    if (
        settings.CORE_AUTOMATION_SUPABASE_URL
        and settings.CORE_AUTOMATION_SUPABASE_API_KEY
    ):
        try:
            _cron_job_store = CronJobStore()
            slack_web_client = (
                SlackWebClient(token=settings.SLACK_BOT_TOKEN)
                if settings.SLACK_BOT_TOKEN
                else None
            )
            _cron_runner = CronJobRunner(
                job_store=_cron_job_store,
                session_service=session_svc,
                agents=_build_cron_agent_registry(),
                slack_web_client=slack_web_client,
            )
            _cron_scheduler = CronSchedulerService(
                job_store=_cron_job_store, runner=_cron_runner
            )
            cron_tools.init(_cron_job_store, _cron_scheduler)
            register_cron_routes(app, _cron_job_store, _cron_scheduler)
            await _cron_scheduler.start()
            drain.register("cron_scheduler", _cron_scheduler.stop)
            logger.info("adk_server_cron_scheduler_started")
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "adk_server_cron_scheduler_unavailable",
                error=str(exc),
                exc_info=True,
            )
            _cron_scheduler = None

        try:
            _ci_browser_job_poller = CiBrowserJobPoller(
                store=CiBrowserJobStore(),
                session_service=session_svc,
                agents=_build_ci_browser_agent_registry(),
            )
            _ci_browser_job_poller.start()
            drain.register("ci_browser_job_poller", _ci_browser_job_poller.stop)
            logger.info("adk_server_ci_browser_job_poller_started")
        except Exception as exc:  # noqa: BLE001
            # Non-fatal: a poller outage must not take the whole server down,
            # same guard as the cron scheduler above.
            logger.error(
                "adk_server_ci_browser_job_poller_unavailable",
                error=str(exc),
                exc_info=True,
            )
            _ci_browser_job_poller = None

    else:
        logger.info("persistent_background_services_disabled_without_supabase")

    # Start background JWKS refresh so public keys stay current.
    from src.auth import get_cloudflare_validator

    get_cloudflare_validator().start_background_refresh()

    # Non-blocking mirror of quality-automation skills/ (SHA-gated; never awaits sync).
    from src.tools.quality_automation_skills_sync import start_background_sync

    start_background_sync()

    # Start the idle reaper for per-session executor workspaces.
    start_reaper()
    logger.info("adk_server_session_workspace_reaper_started")

    # Memory reconciler: heals background memory saves lost to SIGKILL/OOM
    # (see src/memory/reconciler.py). Registered early in drain order so it
    # stops producing saves before drain_pending_saves awaits the in-flight
    # ones. Non-fatal: a reconciler outage only delays healing.
    if (
        settings.ADK_MEMORY_SERVICE_ENABLED
        and settings.ADK_MEMORY_RECONCILE_ENABLED
        and settings.CORE_AUTOMATION_SUPABASE_URL
        and settings.CORE_AUTOMATION_SUPABASE_API_KEY
    ):
        try:
            from src.memory.reconciler import MemoryReconciler

            _memory_reconciler = MemoryReconciler(get_memory_service())
            _memory_reconciler.start()
            drain.register("memory_reconciler", _memory_reconciler.stop)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "adk_server_memory_reconciler_unavailable",
                error=str(exc),
                exc_info=True,
            )

    from src.access_request.okta_access import init_okta_client
    from src.access_request.store import init_access_request_store

    if (
        settings.CORE_AUTOMATION_SUPABASE_URL
        and settings.CORE_AUTOMATION_SUPABASE_API_KEY
    ):
        try:
            init_access_request_store()
            logger.info("adk_server_access_request_store_initialized")
            from src.access_request.service import recover_stuck_approved_requests

            recovery = await recover_stuck_approved_requests()
            if recovery.get("recovered") or recovery.get("failed"):
                logger.info("adk_server_access_request_stuck_recovery", **recovery)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "adk_server_access_request_store_unavailable",
                error=str(exc),
            )
    init_okta_client()

    # Registered last, so every "stop producing new work" hook above has already
    # run by the time this wait begins. Bounded to the same window uvicorn uses
    # to abort leftover SSE, so a long cron run cannot recreate an hours-long
    # Terminating pod (cron is released here and continued on the new replica).
    if _cron_scheduler is not None:
        scheduler = _cron_scheduler

        async def _drain_cron_runs() -> None:
            await scheduler.drain(timeout=GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS)

        drain.register("cron_in_flight_runs", _drain_cron_runs)

    # Background long-term-memory saves (scheduled by save_session_to_memory_callback
    # at turn end) must finish before the process exits. Registered after the cron
    # drain so cron runs that are still finishing can schedule their own saves first.
    from slack_orchestrator.callbacks.session_memory import drain_pending_saves

    async def _drain_memory_saves() -> None:
        await drain_pending_saves(timeout=GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS)

    drain.register("memory_pending_saves", _drain_memory_saves)

    # Long-lived-process memory hygiene: freeze the startup object graph
    # (module imports, singletons — permanent by construction) out of GC
    # tracking so gen-2 collections stop re-walking it, then relax the gen-0
    # threshold to cut GC cycle frequency on this allocation-heavy async
    # server. Env-tunable (GC_FREEZE_ON_STARTUP / GC_GEN0_THRESHOLD) so it
    # can be rolled back from the ConfigMap without a rebuild.
    if settings.GC_FREEZE_ON_STARTUP:
        try:
            gc.collect()
            gc.freeze()
            gc.set_threshold(settings.GC_GEN0_THRESHOLD, 50, 50)
            logger.info(
                "adk_server_gc_tuned",
                gen0_threshold=settings.GC_GEN0_THRESHOLD,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("adk_server_gc_tune_failed", error=str(exc))

    yield

    # Stop background work first. When SIGTERM started the drain this awaits the
    # already-running drain rather than repeating it; when the process is exiting
    # for some other reason (test client teardown, SIGKILL-less crash of the
    # supervising loop) it runs the hooks now. Either way, exactly once.
    await drain.wait()

    # Teardown of resources that in-flight requests share. Deliberately *not*
    # drain hooks: connections still draining during timeout_graceful_shutdown
    # still need the BigQuery client and JWKS keys.
    get_cloudflare_validator().stop_background_refresh()
    from src.tools.quality_automation_skills_sync import stop_background_sync

    stop_background_sync()


app = FastAPI(lifespan=lifespan)

# ── Middleware stack (same order as main.py) ──────────────────────────────────
# CORS_ORIGINS="*" with allow_credentials=True is rejected at startup by the
# P0.5 guard in main.py; adk_server follows the same rule here.
_cors_origins = (
    settings.CORS_ORIGINS.split(",") if settings.CORS_ORIGINS != "*" else ["*"]
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(AuthorizationMiddleware)
app.add_middleware(BotLoggingMiddleware)
add_rate_limit_middleware(app)
# Last-added is outermost. Must wrap every BaseHTTPMiddleware (Auth, BotLogging,
# SlowAPI) so uvicorn does not log CancelledError as ERROR during SIGTERM drain.
app.add_middleware(DrainCancelMiddleware)
register_error_handlers(app)
# ─────────────────────────────────────────────────────────────────────────────

app.include_router(core_brain_internal_router)
app.include_router(slack_proactive_internal_router)
app.include_router(slack_feedback_internal_router)
app.include_router(slack_access_request_internal_router)
app.include_router(health_internal_router)

os.makedirs(settings.BROWSER_MEDIA_PATH, exist_ok=True)

# Get host and port from environment variables (set by docker-compose)
HOST = os.getenv("HOST", "0.0.0.0")  # nosec
PORT = int(os.getenv("ADK_SERVER_PORT", "8000"))


@app.get("/health")
async def health_check():
    """Health check endpoint to verify server is running.

    Returns 503 when a configured cron scheduler or CI browser job poller failed to
    start so that readiness probes and operators can detect the
    degraded state without having to grep logs, and also once shutdown has
    begun — a draining pod still serves the SSE streams it already accepted,
    but must not be handed new traffic.
    There is no liveness probe on this endpoint, so a 503 never triggers a
    restart.
    """
    draining = get_drain_coordinator().is_draining
    persistent_services_enabled = bool(
        settings.CORE_AUTOMATION_SUPABASE_URL
        and settings.CORE_AUTOMATION_SUPABASE_API_KEY
    )
    scheduler_ok = _cron_scheduler is not None and not draining
    poller_ok = _ci_browser_job_poller is not None and not draining
    if draining:
        overall = "draining"
    elif not persistent_services_enabled or (scheduler_ok and poller_ok):
        overall = "ok"
    else:
        overall = "degraded"
    body = {
        "status": overall,
        "service": "adk-server",
        "cron_scheduler": (
            "disabled"
            if not persistent_services_enabled
            else (
                "running"
                if scheduler_ok
                else ("stopped" if draining else "unavailable")
            )
        ),
        "ci_browser_job_poller": (
            "disabled"
            if not persistent_services_enabled
            else (
                "running" if poller_ok else ("stopped" if draining else "unavailable")
            )
        ),
        "draining": draining,
    }
    http_status = (
        status.HTTP_200_OK if overall == "ok" else status.HTTP_503_SERVICE_UNAVAILABLE
    )
    return JSONResponse(content=body, status_code=http_status)


@app.get("/browser-media/{file_path:path}")
@limiter.limit("60/minute")
async def serve_browser_media(file_path: str, request: Request):
    """Serve browser media files (screenshots, PDFs).

    Requires either:
    - A valid ``?exp=...&sig=...`` signed URL (used by internal Slack app
      download calls that do not carry a user JWT), OR
    - A valid Cloudflare Access JWT (set by AuthorizationMiddleware, which
      applies ``auth_only`` to the ``/browser-media`` prefix).

    Path traversal is prevented by resolving the real path and verifying it
    resides inside ``BROWSER_MEDIA_PATH``.
    """
    import mimetypes
    from pathlib import Path

    sig = request.query_params.get("sig")
    exp = request.query_params.get("exp")

    if sig and exp:
        # Validate the HMAC signature (Slack-app internal download path).
        try:
            url_path = f"/browser-media/{file_path}"
            verify_media_url_sig(url_path, sig, exp)
        except ValueError as exc:
            logger.warning(
                "browser_media_invalid_signed_url_for", file_path=file_path, error=exc
            )
            return JSONResponse(status_code=403, content={"error": "Forbidden"})
    # Fall back to JWT auth (set on request.state by AuthorizationMiddleware).
    elif not getattr(request.state, "user_email", None):
        return JSONResponse(status_code=403, content={"error": "Forbidden"})

    # Prevent path traversal by resolving and comparing against the allowed base.
    base = Path(settings.BROWSER_MEDIA_PATH).resolve()
    target = (base / file_path).resolve()
    if base not in target.parents and target != base:
        logger.warning("browser_media_path_traversal_attempt", file_path=file_path)
        return JSONResponse(status_code=403, content={"error": "Forbidden"})

    if not target.is_file():
        return JSONResponse(status_code=404, content={"error": "Not found"})

    media_type, _ = mimetypes.guess_type(str(target))
    return FileResponse(
        str(target), media_type=media_type or "application/octet-stream"
    )


# Session and memory services are initialized on first use.
session_service: BaseSessionService | None = None
memory_service: SupabaseMemoryService | None = None


def get_session_service() -> BaseSessionService:
    """Use Supabase when configured, otherwise keep local sessions in memory."""
    global session_service
    if session_service is None:
        if bool(settings.CORE_AUTOMATION_SUPABASE_URL) != bool(
            settings.CORE_AUTOMATION_SUPABASE_API_KEY
        ):
            raise ValueError(
                "Configure both CORE_AUTOMATION_SUPABASE_URL and CORE_AUTOMATION_SUPABASE_API_KEY, or leave both empty for local sessions."
            )
        if (
            settings.CORE_AUTOMATION_SUPABASE_URL
            and settings.CORE_AUTOMATION_SUPABASE_API_KEY
        ):
            session_service = SupabaseSessionService(
                supabase_url=settings.CORE_AUTOMATION_SUPABASE_URL,
                supabase_api_key=settings.CORE_AUTOMATION_SUPABASE_API_KEY,
            )
        else:
            logger.warning("supabase_unconfigured_using_ephemeral_sessions")
            session_service = InMemorySessionService()
    return session_service


def get_memory_service() -> SupabaseMemoryService | None:
    """Get or create the memory service instance when enabled."""
    global memory_service
    if not settings.ADK_MEMORY_SERVICE_ENABLED:
        return None
    if not (
        settings.CORE_AUTOMATION_SUPABASE_URL
        and settings.CORE_AUTOMATION_SUPABASE_API_KEY
    ):
        return None
    if memory_service is None:
        if not settings.CORE_AUTOMATION_SUPABASE_API_KEY:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY is required but not set in environment variables"
            )
        memory_service = SupabaseMemoryService(
            supabase_url=settings.CORE_AUTOMATION_SUPABASE_URL,
            supabase_api_key=settings.CORE_AUTOMATION_SUPABASE_API_KEY,
        )
    return memory_service


@app.post("/apps/{app_name}/users/{user_id}/sessions/{session_id}")
async def create_session(
    app_name: str, user_id: str, session_id: str, request: Request
):
    """Create or verify a session exists.

    Auth priority (first match wins):
    1. Valid ``X-Internal-Service-Token`` header — used by internal services
       (e.g. Slack bot) that call directly over the Docker network without a
       Cloudflare JWT.
    2. Cloudflare Access JWT with email matching the URL ``user_id`` — used
       when a browser or external client creates its own session directly.

    If neither check passes the request is rejected with 403.
    """
    from google.adk.errors.already_exists_error import AlreadyExistsError

    # ── Auth check ────────────────────────────────────────────────────────────
    # Defense in depth: AuthorizationMiddleware also validates this header and
    # sets ``request.state.is_internal_service_call``; we re-check here so this
    # endpoint stays safe even if the middleware ordering ever changes.
    internal_token = request.headers.get(INTERNAL_SERVICE_TOKEN_HEADER, "")
    if getattr(
        request.state, "is_internal_service_call", False
    ) or validate_internal_service_token(internal_token):
        # Internal service call — proceed without JWT requirement.
        logger.debug(
            "create_session_authenticated_via_internal_service_token_for_",
            user_id=user_id,
        )
    else:
        # Fall back to Cloudflare JWT: email on the token must match user_id.
        # Note: user_id here is expected to be an email for direct/external callers.
        jwt_email = getattr(request.state, "user_email", None)
        if not jwt_email or jwt_email != user_id:
            logger.warning(
                f"[create_session] Auth failed — internal token invalid and "
                f"JWT email '{jwt_email}' != URL user_id '{user_id}'"
            )
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"status": "forbidden", "message": "Access denied."},
            )

    try:
        session_service = get_session_service()
        await session_service.create_session(
            app_name=app_name,
            user_id=user_id,
            session_id=session_id,
        )
        logger.info("created_session_for_app", session_id=session_id, app_name=app_name)
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"status": "ok"},
        )
    except AlreadyExistsError:
        logger.debug(
            "session_already_exists_for_app", session_id=session_id, app_name=app_name
        )
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"status": "conflict", "message": "Session already exists"},
        )
    except Exception as e:
        logger.error(
            "failed_to_create_session", session_id=session_id, error=e, exc_info=True
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status": "error", "message": "Internal server error"},
        )


@app.post("/run_sse")
@limiter.limit("30/minute")
async def run_sse_endpoint(request: Request):
    """Extracts auth context from payload and forward to ADK agent.

    This endpoint:
    1. Extracts authorization context from the HTTP payload
    2. Sets it in the session store (so callbacks can access it)
    3. Forwards the request to the ADK agent
    """
    try:
        # MED-4: Reject oversized payloads before parsing to prevent memory
        # exhaustion from attacker-controlled request bodies. The limit is
        # configurable (ADK_RUN_SSE_MAX_BODY_BYTES) and sized to fit the
        # Slack bot's worst-case base64 image payload.
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > settings.ADK_RUN_SSE_MAX_BODY_BYTES:
            return JSONResponse(
                status_code=413, content={"error": "Request payload too large"}
            )

        # Parse request body
        body = await request.json()

        # Extract request parameters
        user_id = body.get("userId", "unknown")
        session_id = body.get("sessionId", "unknown")
        new_message_data = body.get("newMessage", {})
        app_name = body.get("appName", settings.ADK_AGENT_APP_NAME)
        resume_session = _is_resume_session(body)

        # MED-2: Validate sessionId format to prevent log injection and
        # unexpected characters from reaching the session service.
        if not _SESSION_ID_RE.match(session_id):
            return JSONResponse(
                status_code=400, content={"error": "Invalid sessionId format"}
            )

        # Resolve auth context — never trust raw body fields for access-level /
        # allowed-agents; derive from a validated JWT or HMAC-signed payload only.
        resolved_user_email, resolved_access_level, resolved_allowed_agents = (
            derive_auth_context_from_request(request, body)
        )

        if resolved_access_level == "none":
            logger.warning(
                "run_sse_resolved_access_level_none_for_session_rejecting",
                session_id=session_id,
            )
            return JSONResponse(
                status_code=403,
                content={"error": "Forbidden", "message": "Access denied."},
            )

        session_service = get_session_service()
        if resume_session:
            existing = await session_service.get_session(
                app_name=app_name,
                user_id=user_id,
                session_id=session_id,
            )
            if not _usable_resume_session(existing):
                logger.warning(
                    "run_sse_resume_rejected_no_usable_session",
                    session_id=session_id,
                )
                return JSONResponse(
                    status_code=404,
                    content={
                        "error": "Session not found",
                        "message": "Cannot resume this session.",
                    },
                )

        # Bind auth before streaming starts so the LRU store is populated even when
        # ADK callbacks run outside the SSE generator task (shared Slack threads).
        channel_id = (body.get("authContext") or {}).get("channel_id")
        slack_user_id = (body.get("authContext") or {}).get("slack_user_id")
        user_message = (
            None
            if resume_session or not isinstance(new_message_data, dict)
            else _extract_user_message_text(new_message_data)
        )

        def _bind_run_auth_context() -> None:
            set_authorization_context(
                allowed_agents=resolved_allowed_agents,
                user_email=resolved_user_email,
                access_level=resolved_access_level,
                session_id=session_id,
                channel_id=channel_id,
                slack_user_id=slack_user_id,
                user_message=user_message or None,
            )

        try:
            _bind_run_auth_context()
            logger.info(
                f"[run_sse] Pre-bound auth context for session {session_id}: "
                f"access={resolved_access_level}"
            )
        except Exception as e:
            logger.error(
                f"Failed to pre-bind authorization context for session {session_id}: {e}",
                exc_info=True,
            )

        # Session should already exist (create_session before a normal run;
        # resume refused above when history is missing).
        runner = Runner(
            app=wrap_app(
                name=app_name,
                root_agent=clone_orchestrator_for_run(),
                plugins=[
                    _error_handler_plugin,
                    _authorization_context_plugin,
                    _session_workspace_plugin,
                    _reflect_and_retry_plugin,
                    _tool_error_handler_plugin,
                    _context_summarization_plugin,
                    _llm_usage_ledger_plugin,
                    _testmu_media_plugin,
                ],
            ),
            session_service=session_service,
            memory_service=get_memory_service(),
            artifact_service=_artifact_service,
        )

        new_message = _run_message_from_body(body)

        from slack_orchestrator.callbacks import clear_authorization_context

        async def event_generator() -> AsyncGenerator[str]:
            slot_wait_start = time.monotonic()
            await _run_sse_semaphore.acquire()
            logger.info(
                "run_sse_slot_acquired",
                session_id=session_id,
                queue_wait_seconds=round(time.monotonic() - slot_wait_start, 3),
                max_connections=settings.ADK_STREAM_MAX_CONNECTIONS,
            )
            try:
                async for chunk in _run_sse_event_stream():
                    yield chunk
            finally:
                _run_sse_semaphore.release()
                logger.debug("run_sse_slot_released", session_id=session_id)

        async def _run_sse_event_stream() -> AsyncGenerator[str]:
            # Re-bind in the SSE task so ContextVars are set for this async context.
            try:
                _bind_run_auth_context()
                logger.info(
                    f"[run_sse] Set auth context for session {session_id}: "
                    f"access={resolved_access_level}"
                )
            except Exception as e:
                logger.error(
                    f"Failed to set authorization context for session {session_id}: {e}",
                    exc_info=True,
                )

            # Bind the per-session executor workspace before the agent run so
            # tool callbacks (which copy this context) confine all I/O to it.
            try:
                bind_session_workspace(session_id)
            except Exception as e:  # noqa: BLE001
                logger.error(
                    "failed_to_bind_session_workspace",
                    session_id=session_id,
                    error=str(e),
                )

            bind_log_context(
                session_id=session_id,
                user_id=user_id,
                app_name=app_name,
                channel_id=channel_id,
                slack_user_id=slack_user_id,
                entrypoint="slack",
                cost_source="slack",
                actor_id=slack_user_id,
                actor_label=slack_user_id,
            )

            # The agent run is consumed in a background task that pushes each
            # serialized SSE frame onto a queue. The outer loop then waits on
            # that queue with a timeout: whenever no real event arrives within
            # ADK_SSE_HEARTBEAT_INTERVAL_SECONDS (e.g. while a slow long-running
            # tool is in flight) it emits an SSE
            # comment heartbeat. Comment lines (starting with ':') are ignored
            # by SSE clients but keep bytes flowing so the slack bot's HTTP read
            # timeout is not tripped during a legitimately long wait.
            _SENTINEL = object()
            queue: asyncio.Queue = asyncio.Queue()

            async def _drain_run() -> None:
                try:
                    async for event in runner.run_async(
                        user_id=user_id,
                        session_id=session_id,
                        new_message=new_message,
                        run_config=default_run_config(),
                    ):
                        try:
                            event_json = event.model_dump_json()
                        except AttributeError:
                            try:
                                event_json = json.dumps(event.model_dump(), default=str)
                            except (AttributeError, TypeError):
                                event_json = json.dumps({"event": str(event)})
                        await queue.put(f"data: {event_json}\n\n")
                except Exception as run_exc:  # noqa: BLE001
                    logger.error(
                        "run_sse_stream_failed",
                        session_id=session_id,
                        error=run_exc,
                        exc_info=True,
                    )
                    err_json = json.dumps(
                        {
                            "error": "AGENT_RUN_FAILED",
                            "message": (
                                "The agent run ended unexpectedly. Please try again."
                            ),
                            # Structured fields so SSE consumers (Slack app,
                            # cron runner) can distinguish "provider rejected
                            # the request" / "context window exceeded" from a
                            # genuine output-token cap instead of guessing.
                            "error_type": type(run_exc).__name__,
                            "error_category": _categorize_run_exception(run_exc),
                            "error_detail": str(run_exc)[:300],
                        }
                    )
                    await queue.put(f"data: {err_json}\n\n")
                finally:
                    await queue.put(_SENTINEL)

            run_task = asyncio.create_task(_drain_run())
            heartbeat = float(settings.ADK_SSE_HEARTBEAT_INTERVAL_SECONDS)
            # Same cap as the Slack bot client so a looping agent cannot hold
            # a /run_sse semaphore slot after SLACKBOT_TIMEOUT.
            stream_started = time.monotonic()
            stream_timeout = float(settings.SLACKBOT_TIMEOUT)
            try:
                while True:
                    if time.monotonic() - stream_started >= stream_timeout:
                        logger.warning(
                            "run_sse_wall_clock_timeout",
                            session_id=session_id,
                            timeout_s=stream_timeout,
                        )
                        # Notify the client with a structured event before
                        # closing. Previously the stream just ended mid-turn,
                        # which looked like the agent had silently stopped.
                        timeout_json = json.dumps(
                            {
                                "error": "AGENT_RUN_TIMEOUT",
                                "message": (
                                    "The agent run exceeded the "
                                    f"{int(stream_timeout)}s wall-clock limit "
                                    "and was stopped. Work already committed "
                                    "(branches, commits, PR updates) is kept; "
                                    "re-run or continue from the last step."
                                ),
                                "error_type": "WallClockTimeout",
                                "error_category": "timeout",
                                "error_detail": (
                                    f"run_sse wall-clock timeout after "
                                    f"{int(stream_timeout)}s"
                                ),
                            }
                        )
                        yield f"data: {timeout_json}\n\n"
                        break
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=heartbeat)
                    except TimeoutError:
                        # No agent event within the interval — keep the
                        # connection warm so the client does not read-timeout.
                        yield ": heartbeat\n\n"
                        continue
                    if item is _SENTINEL:
                        break
                    yield item
            finally:
                run_task.cancel()
                try:
                    await run_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
                # Always clear the auth context when the generator finishes or
                # is cancelled so ContextVar values don't leak into future tasks.
                try:
                    clear_authorization_context(session_id=session_id)
                except Exception:  # nosec B110
                    pass
                try:
                    clear_log_context()
                except Exception:  # nosec B110
                    pass
                # Unbind the session workspace (keeps the dir; reaper handles TTL).
                try:
                    release_session_workspace()
                except Exception:  # nosec B110
                    pass

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
        )
    except Exception as e:
        logger.error("error_in_run_sse_endpoint", error=e, exc_info=True)
        return JSONResponse(
            status_code=500,
            content={"error": "Internal server error"},
        )


if __name__ == "__main__":
    from src.shutdown import DrainingUvicornServer, build_draining_uvicorn_config

    # Initialize session service on startup to catch configuration errors early
    try:
        get_session_service()
        logger.info("adk_server_starting_on", host=HOST, port=PORT)
    except ValueError as e:
        logger.error("failed_to_initialize_session_service", error=e)
        raise

    # DrainingUvicornServer instead of uvicorn.run(): identical serving
    # behaviour, but SIGTERM also starts the background-singleton drain instead
    # of leaving it until uvicorn has finished draining connections. Note this
    # relies on SIGTERM actually reaching this process — PID 1 in the pod is
    # `uv run`, which forwards it (see tests/src/test_shutdown_signal.py).
    DrainingUvicornServer(
        build_draining_uvicorn_config(app, host=HOST, port=PORT)
    ).run()
