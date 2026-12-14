"""ADK (Agent Development Kit) HTTP client."""

import json
import random
import threading
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http import HTTPStatus

import httpx

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

INTERNAL_SERVICE_TOKEN_HEADER = "X-Internal-Service-Token"  # nosec B105


@dataclass(frozen=True, slots=True)
class StreamSlotAcquisition:
    """Result of waiting for an ADK SSE stream slot."""

    queue_wait_seconds: float
    queued_ahead: int
    slots_full_at_enqueue: bool
    active_streams_at_enqueue: int
    stream_max_connections: int


_STREAM_RETRY_MAX_RETRIES = 2  # + the initial attempt = 3 total tries
# Extra tries after the first SSE event, using resumeSession (not the original
# user message). Enough for Service/endpoint propagation; still seconds.
_STREAM_RESUME_MAX_RETRIES = 4
_STREAM_RETRY_BACKOFF_BASE_SECONDS = 0.5  # exponential cap doubles each attempt


def _is_retryable_http_status(err: httpx.HTTPStatusError) -> bool:
    response = getattr(err, "response", None)
    return response is not None and response.status_code in _RETRYABLE_HTTP_STATUSES


def _resume_stream_payload(payload: dict) -> dict:
    """Build a /run_sse body that continues a session without replaying newMessage."""
    resumed = {
        "appName": payload.get("appName"),
        "userId": payload.get("userId"),
        "sessionId": payload.get("sessionId"),
        "streaming": payload.get("streaming", False),
        "resumeSession": True,
    }
    auth_context = payload.get("authContext")
    if auth_context is not None:
        resumed["authContext"] = auth_context
    return resumed


# Pre-event retries use this set only when *no* SSE `data:` event has been
# yielded (heartbeats are comments and do not count). After the first event,
# the same errors trigger a resumeSession reconnect instead of replaying
# newMessage. ReadTimeout is excluded: heartbeats keep the socket alive, and
# a wall-clock cap in ``_iter_sse_stream`` is what ends a stuck run. Retrying
# a timeout risks a second concurrent run.
_STREAM_RETRY_TRANSIENT_ERRORS = (
    httpx.ConnectTimeout,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
    httpx.ReadError,
)
# Draining/old pods can still answer POST /run_sse with these until kube-proxy
# moves the Service. Treat them like a dropped connection so Slack resume does
# not post HTTP_ERROR_MESSAGE during an conductor-server roll.
_RETRYABLE_HTTP_STATUSES = frozenset({502, 503, 504})

SERVER_SIDE_HEALTH_CHECK_NAMES = (
    "supabase",
    "browser_server",
    "bigquery",
    "gorules",
    "clickup",
    "mailisk",
    "langfuse",
    "atlas",
    "posthog",
    "incident_io",
    "datadog_core",
    "github",
)


class ADKClient:
    """Client for interacting with the ADK agent API."""

    def __init__(  # noqa: PLR0913
        self,
        base_url: str,
        app_name: str,
        timeout: float = 3000.0,
        stream_max_connections: int = 100,
        stream_queue_timeout: float = 600.0,
        session_read_timeout: float = 180.0,
        internal_service_token: str = "",  # nosec B107
    ) -> None:
        """Initialize the ADK client.

        Args:
            base_url: Base URL for the ADK service
            app_name: Name of the ADK agent application
            timeout: Request timeout in seconds for SSE streams (default: 3000)
            stream_max_connections: Maximum number of concurrent SSE streams.
                Requests that arrive when all slots are busy are queued and
                processed in order as slots free up, rather than being dropped.
            stream_queue_timeout: Seconds a queued request will wait for a free
                slot before giving up and raising PoolTimeout. Set to 0 to fail
                immediately when all slots are occupied.
            session_read_timeout: Read timeout in seconds for lightweight
                session-management calls (default: 180). Must be generous:
                under heavy SSE load the ADK server's event loop can starve
                even quick session-creation DB calls well past 60s.
            internal_service_token: Shared secret for service-to-service calls
                to the ADK server (sent as ``X-Internal-Service-Token`` header).
                Must match ``ADK_INTERNAL_SERVICE_TOKEN`` on the server side.

        """
        self.base_url = base_url.rstrip("/")
        self.app_name = app_name
        self.timeout = timeout
        self.run_url = f"{self.base_url}/run_sse"
        self._internal_service_token = internal_service_token
        if not internal_service_token:
            raise RuntimeError(
                "slack_app ADKClient: ADK_INTERNAL_SERVICE_TOKEN must be set for "
                "internal service-to-service authentication."
            )
        self._stream_max_connections = stream_max_connections
        self._stream_queue_timeout = stream_queue_timeout

        # Semaphore acts as the concurrency gate and implicit queue.
        # acquire() blocks the caller until a slot is free (up to
        # stream_queue_timeout), then the SSE stream runs; release() in the
        # finally block makes the slot available to the next queued request.
        self._stream_semaphore = threading.Semaphore(stream_max_connections)

        # Requests blocked on semaphore.acquire() — not holders already streaming.
        self._queue_waiters = 0
        self._queue_waiters_lock = threading.Lock()

        # Short-timeout client for lightweight session management calls.
        # Kept separate so a full semaphore never blocks session creation.
        # Explicit per-phase timeouts: connect and pool are short because the
        # adk-server is on the same Docker network; read is generous to survive
        # a cold Supabase round-trip on the server side, and further raised via
        # session_read_timeout because a saturated ADK event loop (many active
        # SSE streams) can starve even quick session-creation calls past 60s.
        self._session_client = httpx.Client(
            timeout=httpx.Timeout(
                connect=5.0, read=session_read_timeout, write=10.0, pool=5.0
            )
        )

        # The httpx pool is sized to match the semaphore so there is always a
        # free TCP connection available the moment a semaphore slot is granted.
        self._stream_client = httpx.Client(
            timeout=httpx.Timeout(timeout=self.timeout),
            limits=httpx.Limits(
                max_connections=stream_max_connections,
                max_keepalive_connections=max(5, stream_max_connections // 10),
            ),
        )

    # ── Public helpers ────────────────────────────────────────────────────────

    @property
    def active_streams(self) -> int:
        """Number of SSE streams currently running."""
        # Semaphore internal value = remaining slots; active = max - remaining.
        return self._stream_max_connections - self._stream_semaphore._value  # noqa: SLF001

    @property
    def queued_requests(self) -> int:
        """Number of requests blocked waiting for semaphore.acquire()."""
        with self._queue_waiters_lock:
            return self._queue_waiters

    @contextmanager
    def hold_stream_slot(
        self,
        on_queue_wait_start: Callable[[StreamSlotAcquisition], None] | None = None,
    ) -> Iterator[StreamSlotAcquisition]:
        """Acquire an SSE stream slot; release when the context exits.

        Callers should acquire a slot **before** ``ensure_session`` or other
        ADK prep so queued requests do not consume server capacity while waiting.
        ``on_queue_wait_start`` is invoked before blocking on the semaphore so
        callers can notify users while the request is actually queued.
        """
        with self._queue_waiters_lock:
            self._queue_waiters += 1
            queued_ahead = max(0, self._queue_waiters - 1)

        active_streams_at_enqueue = self.active_streams
        slots_full_at_enqueue = (
            active_streams_at_enqueue >= self._stream_max_connections
        )
        wait_start = time.monotonic()
        logger.info(
            "adk_stream_slot_wait_start",
            active_streams=active_streams_at_enqueue,
            stream_max_connections=self._stream_max_connections,
            queued=self._queue_waiters,
            queued_ahead=queued_ahead,
            slots_full_at_enqueue=slots_full_at_enqueue,
        )
        acquired = False
        try:
            if on_queue_wait_start is not None:
                on_queue_wait_start(
                    StreamSlotAcquisition(
                        queue_wait_seconds=0.0,
                        queued_ahead=queued_ahead,
                        slots_full_at_enqueue=slots_full_at_enqueue,
                        active_streams_at_enqueue=active_streams_at_enqueue,
                        stream_max_connections=self._stream_max_connections,
                    )
                )
            acquired = self._stream_semaphore.acquire(
                timeout=self._stream_queue_timeout or None
            )
            queue_wait_seconds = time.monotonic() - wait_start
        finally:
            with self._queue_waiters_lock:
                self._queue_waiters -= 1

        if not acquired:
            raise httpx.PoolTimeout(
                f"Request waited {self._stream_queue_timeout}s for an ADK "
                "stream slot but none became available."
            )

        try:
            logger.info(
                "adk_stream_slot_acquired_active",
                active_streams=self.active_streams,
                stream_max_connections=self._stream_max_connections,
                queue_wait_seconds=round(queue_wait_seconds, 3),
                queued_ahead=queued_ahead,
            )
            yield StreamSlotAcquisition(
                queue_wait_seconds=queue_wait_seconds,
                queued_ahead=queued_ahead,
                slots_full_at_enqueue=slots_full_at_enqueue,
                active_streams_at_enqueue=active_streams_at_enqueue,
                stream_max_connections=self._stream_max_connections,
            )
        finally:
            if acquired:
                self._stream_semaphore.release()
                logger.debug(
                    "adk_stream_slot_released_active",
                    active_streams=self.active_streams,
                    stream_max_connections=self._stream_max_connections,
                )

    # ── Session management ────────────────────────────────────────────────────

    def ensure_session(self, user_id: str, session_id: str) -> None:
        """Ensure a session exists for the user.

        Creates a new session or verifies an existing one.  Retries up to
        ``_SESSION_MAX_RETRIES`` times on transient network errors
        (ReadTimeout, ConnectTimeout, ConnectError, RemoteProtocolError,
        ReadError) with exponential back-off so that brief ADK server
        congestion does not surface as a hard failure to the Slack user.

        Args:
            user_id: The user ID
            session_id: The session ID (typically thread_ts in Slack)

        Raises:
            httpx.HTTPStatusError: If session creation fails (except for 409 Conflict)
            httpx.ReadTimeout | httpx.ConnectTimeout | httpx.ConnectError
            | httpx.RemoteProtocolError | httpx.ReadError:
                Re-raised after all retry attempts are exhausted.

        """
        _SESSION_MAX_RETRIES = 2
        # Seconds; doubles each attempt. Generous enough that retrying into a
        # saturated ADK server gives its event loop time to recover instead of
        # immediately adding another request to the backlog.
        _SESSION_BACKOFF_BASE = 5.0

        session_url = f"{self.base_url}/apps/{self.app_name}/users/{user_id}/sessions/{session_id}"
        logger.info("ensuring_session_exists_at", session_url=session_url)

        headers: dict[str, str] = {}
        if self._internal_service_token:
            headers[INTERNAL_SERVICE_TOKEN_HEADER] = self._internal_service_token

        # Not shared with _STREAM_RETRY_TRANSIENT_ERRORS: this POST creates a
        # session (idempotent - a 409 on retry is treated as success below),
        # so a ReadTimeout here is safe to retry. The stream retry path
        # deliberately excludes ReadTimeout because a slow-to-flush agent
        # run is not idempotent - see that constant's comment for why.
        _transient_errors = (
            httpx.ReadTimeout,
            httpx.ConnectTimeout,
            httpx.ConnectError,
            httpx.RemoteProtocolError,
            httpx.ReadError,
        )

        last_err: Exception | None = None
        for attempt in range(_SESSION_MAX_RETRIES + 1):
            try:
                t0 = time.monotonic()
                response = self._session_client.post(
                    session_url, json={}, headers=headers
                )
                response.raise_for_status()
                logger.info("session_created_updated_successfully")
                return
            except httpx.HTTPStatusError as http_err:
                if http_err.response.status_code == HTTPStatus.CONFLICT:
                    logger.debug("session_already_exists_409_conflict_continuing")
                    return
                raise
            except _transient_errors as err:
                elapsed = time.monotonic() - t0
                last_err = err
                if attempt < _SESSION_MAX_RETRIES:
                    backoff = _SESSION_BACKOFF_BASE * (2**attempt)
                    logger.warning(
                        "ensure_session_transient_error_retrying",
                        failed_attempt=attempt + 1,
                        max_attempts=_SESSION_MAX_RETRIES + 1,
                        elapsed_seconds=round(elapsed, 2),
                        backoff_seconds=backoff,
                        error_type=type(err).__name__,
                        error=str(err),
                    )
                    time.sleep(backoff)
                else:
                    logger.error(
                        "ensure_session_retry_exhausted",
                        attempts=_SESSION_MAX_RETRIES + 1,
                        error_type=type(err).__name__,
                        error=str(err),
                    )

        raise last_err  # type: ignore[misc]

    # ── Streaming ─────────────────────────────────────────────────────────────

    def run_agent_stream(
        self,
        query: str,
        user_id: str,
        session_id: str,
        streaming: bool = False,
        auth_context: dict | None = None,
        message_parts: list[dict] | None = None,
        stop_event: threading.Event | None = None,
        *,
        slot_held: bool = False,
        resume_session: bool = False,
    ) -> Generator[dict]:
        """Run the ADK agent with a user query and stream events.

        When all stream slots are busy, the call blocks and queues until a slot
        frees up (or ``stream_queue_timeout`` expires).

        Args:
            query: The user's query text (used as a fallback text part when
                ``message_parts`` is not provided).
            user_id: The user ID
            session_id: The session ID (typically thread_ts in Slack)
            streaming: Enable token-level streaming for model responses
            auth_context: Optional authorization context dict with allowed_agents,
                access_level, etc.
            message_parts: Optional explicit list of ADK part dicts (e.g. text parts
                and ``inline_data`` image parts).  When provided, used verbatim as
                ``newMessage.parts``; otherwise a single text part is built from
                *query*.
            stop_event: Optional threading.Event that, when set, aborts the stream
                early. The HTTP connection is closed and iteration stops.
                Also controls cancellation *during* a retry backoff sleep
                (see ``_iter_sse_stream_with_retry``): with a stop_event,
                cancellation is immediate; without one (``None``), a backoff
                sleep cannot be interrupted.
            slot_held: When True, the caller already holds a slot via
                ``hold_stream_slot()`` and this method will not acquire or
                release the semaphore.
            resume_session: When True, send ``resumeSession: true`` and omit
                ``newMessage`` so the server continues the existing session.

        Yields:
            Individual event dictionaries as they arrive

        Raises:
            httpx.HTTPStatusError: If the ADK request returns a 4xx/5xx response
            httpx.ConnectTimeout | httpx.ConnectError | httpx.RemoteProtocolError
            | httpx.ReadError:
                Re-raised after ``_iter_sse_stream_with_retry``'s retries are
                exhausted (pre-event: 3 tries; after events: resume tries).
            httpx.ReadTimeout: Re-raised immediately, never retried.
            httpx.PoolTimeout: If the request waited longer than
                ``stream_queue_timeout`` for a free slot

        """
        parts: list[dict] = message_parts if message_parts else [{"text": query}]

        payload = {
            "appName": self.app_name,
            "userId": user_id,
            "sessionId": session_id,
            "streaming": streaming,
        }
        if resume_session:
            payload["resumeSession"] = True
        else:
            payload["newMessage"] = {"role": "user", "parts": parts}

        if auth_context:
            payload["authContext"] = auth_context
            logger.debug("including_auth_context_in_payload", auth_context=auth_context)

        if slot_held:
            yield from self._iter_sse_stream_with_retry(payload, stop_event)
            return

        with self.hold_stream_slot():
            yield from self._iter_sse_stream_with_retry(payload, stop_event)

    def _iter_sse_stream_with_retry(
        self,
        payload: dict,
        stop_event: threading.Event | None,
    ) -> Generator[dict]:
        """Retry ``_iter_sse_stream`` on connection drops.

        Two phases, in order:

        1. Original ``newMessage`` payload, up to
           ``_STREAM_RETRY_MAX_RETRIES + 1`` attempts, only while no SSE
           ``data:`` event has been yielded.
        2. After the first event, ``resumeSession`` without ``newMessage``,
           up to ``_STREAM_RESUME_MAX_RETRIES`` attempts. Replaying the
           original user text would duplicate tools.

        ``stop_event`` ends the generator with ``return`` (user cancel), not
        a connection error.
        """
        ever_yielded = False

        def _emit(stream_payload: dict) -> Generator[dict]:
            nonlocal ever_yielded
            for event in self._iter_sse_stream(stream_payload, stop_event):
                ever_yielded = True
                yield event

        def _stop_requested(err: BaseException) -> bool:
            if stop_event is None or not stop_event.is_set():
                return False
            logger.info(
                "adk_stream_retry_aborted_stop_event_set",
                error_type=type(err).__name__,
                error=str(err),
                yielded_any=ever_yielded,
            )
            return True

        def _backoff(attempt_index: int, *, resume: bool, err: BaseException) -> bool:
            """Sleep; return True if ``stop_event`` fired during the wait."""
            backoff_cap = _STREAM_RETRY_BACKOFF_BASE_SECONDS * (2**attempt_index)
            backoff = random.uniform(0, backoff_cap)  # nosec B311
            logger.warning(
                (
                    "adk_stream_resume_retrying"
                    if resume
                    else "adk_stream_transient_error_retrying"
                ),
                failed_attempt=attempt_index + 1,
                max_attempts=(
                    _STREAM_RESUME_MAX_RETRIES
                    if resume
                    else _STREAM_RETRY_MAX_RETRIES + 1
                ),
                backoff_seconds=round(backoff, 2),
                error_type=type(err).__name__,
                error=str(err),
                yielded_any=ever_yielded,
            )
            if stop_event is not None:
                if stop_event.wait(backoff):
                    logger.info(
                        "adk_stream_retry_aborted_stop_event_set_during_backoff",
                        failed_attempt=attempt_index + 1,
                        resume=resume,
                    )
                    return True
                return False
            time.sleep(backoff)
            return False

        resume_after_events = False
        for attempt in range(_STREAM_RETRY_MAX_RETRIES + 1):
            try:
                yield from _emit(payload)
                if attempt > 0:
                    logger.info(
                        "adk_stream_retry_succeeded",
                        original_failures=attempt,
                    )
                return
            except (*_STREAM_RETRY_TRANSIENT_ERRORS, httpx.HTTPStatusError) as err:
                if isinstance(
                    err, httpx.HTTPStatusError
                ) and not _is_retryable_http_status(err):
                    raise
                if _stop_requested(err):
                    return
                if ever_yielded:
                    if _backoff(0, resume=True, err=err):
                        return
                    resume_after_events = True
                    break
                if attempt >= _STREAM_RETRY_MAX_RETRIES:
                    logger.error(
                        "adk_stream_retry_exhausted",
                        attempts=_STREAM_RETRY_MAX_RETRIES + 1,
                        error_type=type(err).__name__,
                        error=str(err),
                        active_streams=self.active_streams,
                        yielded_any=False,
                    )
                    raise
                if _backoff(attempt, resume=False, err=err):
                    return

        if not resume_after_events:
            return

        resume_payload = _resume_stream_payload(payload)
        for attempt in range(_STREAM_RESUME_MAX_RETRIES):
            try:
                yield from _emit(resume_payload)
                logger.info(
                    "adk_stream_retry_succeeded",
                    resume_failures=attempt + 1,
                )
                return
            except (*_STREAM_RETRY_TRANSIENT_ERRORS, httpx.HTTPStatusError) as err:
                if isinstance(
                    err, httpx.HTTPStatusError
                ) and not _is_retryable_http_status(err):
                    raise
                if _stop_requested(err):
                    return
                if attempt >= _STREAM_RESUME_MAX_RETRIES - 1:
                    logger.error(
                        "adk_stream_resume_retry_exhausted",
                        attempts=attempt + 1,
                        error_type=type(err).__name__,
                        error=str(err),
                        active_streams=self.active_streams,
                    )
                    raise
                if _backoff(attempt + 1, resume=True, err=err):
                    return

    def _iter_sse_stream(
        self,
        payload: dict,
        stop_event: threading.Event | None,
    ) -> Generator[dict]:
        """POST ``/run_sse`` and yield parsed SSE events (no semaphore handling)."""
        headers: dict[str, str] = {}
        if self._internal_service_token:
            headers[INTERNAL_SERVICE_TOKEN_HEADER] = self._internal_service_token

        deadline = time.monotonic() + self.timeout
        with self._stream_client.stream(
            "POST", self.run_url, json=payload, headers=headers
        ) as response:
            response.raise_for_status()

            for line in response.iter_lines():
                # Heartbeats reset httpx's per-read timeout, so a hung agent
                # would hold a stream slot forever without this wall-clock cap.
                if time.monotonic() >= deadline:
                    logger.warning(
                        "adk_sse_wall_clock_timeout",
                        timeout_s=self.timeout,
                    )
                    response.close()
                    raise httpx.ReadTimeout(
                        f"ADK SSE stream exceeded {self.timeout}s wall-clock limit."
                    )
                if stop_event is not None and stop_event.is_set():
                    logger.info("stop_event_set_closing_adk_sse_stream_early")
                    response.close()
                    return

                if line.startswith("data: "):
                    try:
                        event = json.loads(line[6:])
                        yield event
                    except json.JSONDecodeError as e:
                        logger.warning(
                            "failed_to_parse_sse_event_line", error=e, line=line
                        )
                        continue

    def run_health_check(
        self,
        progress_callback: Callable[[list[dict], str], None] | None = None,
    ) -> dict:
        """Run all post-deploy health checks and return a combined report.

        Architecture
        ------------
        The ADK server reachability check is performed **here, in the Slack bot
        process**, by calling ``GET {base_url}/health`` directly.  This gives a
        meaningful "can the bot reach the ADK server?" signal.

        The remaining dependency probes (Supabase, browser
        server, GitHub) require server-side infrastructure (credentials, workload
        identity) and are run via ``POST /internal/health-check`` on the ADK
        server.

        Returns:
            dict with keys:
                ``overall``: ``"ok"`` | ``"degraded"``
                ``checks``: list of ``{name, ok, detail, latency_ms}`` dicts

        """
        import time

        checks: list[dict] = []

        def _emit_progress(title: str) -> None:
            if progress_callback is None:
                return
            try:
                progress_callback(list(checks), title)
            except Exception as err:
                logger.warning("health_check_progress_callback_failed", error=err)

        # ── 1. ADK server reachability (Slack-bot side) ───────────────────────
        adk_health_url = f"{self.base_url}/health"
        t0 = time.monotonic()
        try:
            resp = self._session_client.get(adk_health_url, timeout=10.0)
            latency_ms = int((time.monotonic() - t0) * 1000)
            body = (
                resp.json()
                if resp.headers.get("content-type", "").startswith("application/json")
                else {}
            )
            adk_ok = resp.status_code == 200
            detail = body.get("status", f"HTTP {resp.status_code}")
            if not adk_ok:
                detail = f"HTTP {resp.status_code} — {body.get('status', 'degraded')}"
            checks.append(
                {
                    "name": "adk_server",
                    "ok": adk_ok,
                    "detail": detail,
                    "latency_ms": latency_ms,
                }
            )
            _emit_progress("Post-deploy health checks: checked ADK server")
        except httpx.RequestError as err:
            latency_ms = int((time.monotonic() - t0) * 1000)
            checks.append(
                {
                    "name": "adk_server",
                    "ok": False,
                    "detail": f"Cannot reach {self.base_url}: {err}",
                    "latency_ms": latency_ms,
                }
            )
            _emit_progress("Post-deploy health checks: ADK server failed")
        except Exception as err:
            latency_ms = int((time.monotonic() - t0) * 1000)
            checks.append(
                {
                    "name": "adk_server",
                    "ok": False,
                    "detail": f"Unexpected error: {err}",
                    "latency_ms": latency_ms,
                }
            )
            _emit_progress("Post-deploy health checks: ADK server failed")

        # ── 2. Okta authorization check (Slack-bot side) ─────────────────────
        # Okta is configured on the Slack bot, not on the ADK server. Validate
        # it here so the health report matches the runtime that performs
        # Slack-user authorization.
        okta_t0 = time.monotonic()
        domain = (settings.OKTA_DOMAIN or "").rstrip("/")
        token = settings.OKTA_API_TOKEN or ""
        if not domain and not token:
            # Okta is optional; the built-in CONDUCTOR_*_USERS lists (or no
            # user authorization at all) are valid configurations.
            checks.append(
                {
                    "name": "okta",
                    "ok": True,
                    "detail": "skipped (not configured)",
                    "latency_ms": 0,
                }
            )
            _emit_progress("Post-deploy health checks: checked Slack-side services")
        else:
            try:
                if not domain:
                    raise ValueError("OKTA_DOMAIN is not configured")
                if not token:
                    raise ValueError("OKTA_API_TOKEN is not configured")
                resp = self._session_client.get(
                    f"{domain}/api/v1/users",
                    params={"limit": 1},
                    headers={
                        "Authorization": f"SSWS {token}",
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                    },
                    timeout=10.0,
                )
                resp.raise_for_status()
                users = resp.json()
                visible_count = len(users) if isinstance(users, list) else "unknown"
                checks.append(
                    {
                        "name": "okta",
                        "ok": True,
                        "detail": (
                            f"users_visible={visible_count}; "
                            f"read_group_configured={bool(settings.OKTA_READ_GROUP)}; "
                            f"write_group_configured={bool(settings.OKTA_WRITE_GROUP)}"
                        ),
                        "latency_ms": int((time.monotonic() - okta_t0) * 1000),
                    }
                )
            except Exception as err:
                checks.append(
                    {
                        "name": "okta",
                        "ok": False,
                        "detail": str(err),
                        "latency_ms": int((time.monotonic() - okta_t0) * 1000),
                    }
                )
            _emit_progress("Post-deploy health checks: checked Slack-side services")

        if not checks[0].get("ok"):
            skipped_detail = "Skipped because the Slack bot cannot reach the ADK server"
            checks.extend(
                {
                    "name": name,
                    "ok": False,
                    "detail": skipped_detail,
                    "latency_ms": 0,
                }
                for name in SERVER_SIDE_HEALTH_CHECK_NAMES
            )
            return {"overall": "degraded", "checks": checks}

        # ── 3. Server-side dependency checks ─────────────────────────────────
        internal_url = f"{self.base_url}/internal/health-check"
        headers: dict[str, str] = {}
        if self._internal_service_token:
            headers[INTERNAL_SERVICE_TOKEN_HEADER] = self._internal_service_token
        try:
            _emit_progress("Post-deploy health checks: running server-side checks")
            response = self._session_client.post(
                internal_url,
                json={},
                headers=headers,
                timeout=httpx.Timeout(connect=5.0, read=600.0, write=10.0, pool=5.0),
            )
            response.raise_for_status()
            server_data = response.json()
            server_checks: list[dict] = (
                server_data.get("checks", []) if isinstance(server_data, dict) else []
            )
            checks.extend(server_checks)
            _emit_progress("Post-deploy health checks: server-side checks finished")
        except httpx.HTTPStatusError as err:
            status_code = err.response.status_code
            hint = (
                " — is the ADK server running the latest code?"
                if status_code == 404
                else ""
            )
            for name in SERVER_SIDE_HEALTH_CHECK_NAMES:
                checks.append(
                    {
                        "name": name,
                        "ok": False,
                        "detail": f"HTTP {status_code} from internal endpoint{hint}",
                        "latency_ms": 0,
                    }
                )
            logger.warning(
                "health_check_internal_http_error", status_code=status_code, error=err
            )
        except httpx.RequestError as err:
            for name in SERVER_SIDE_HEALTH_CHECK_NAMES:
                checks.append(
                    {
                        "name": name,
                        "ok": False,
                        "detail": f"Could not reach internal endpoint: {err}",
                        "latency_ms": 0,
                    }
                )
            logger.warning("health_check_internal_connection_error", error=err)
        except Exception as err:
            for name in SERVER_SIDE_HEALTH_CHECK_NAMES:
                checks.append(
                    {
                        "name": name,
                        "ok": False,
                        "detail": f"Unexpected error: {err}",
                        "latency_ms": 0,
                    }
                )
            logger.error(
                "health_check_internal_unexpected_error", error=err, exc_info=True
            )

        overall = "ok" if all(c.get("ok") for c in checks) else "degraded"
        return {"overall": overall, "checks": checks}

    def classify_proactive_message(
        self,
        message_text: str,
        *,
        is_thread_reply: bool = False,
    ) -> dict | None:
        """Classify a watched-channel message for proactive Conductor relevance.

        Returns:
            Parsed JSON body on success, or None on transport/HTTP errors.

        """
        url = f"{self.base_url}/internal/slack/proactive-classify"
        headers: dict[str, str] = {}
        if self._internal_service_token:
            headers[INTERNAL_SERVICE_TOKEN_HEADER] = self._internal_service_token
        payload = {
            "message_text": message_text,
            "is_thread_reply": is_thread_reply,
        }
        try:
            response = self._session_client.post(
                url,
                json=payload,
                headers=headers,
                timeout=90.0,
            )
            response.raise_for_status()
            data = response.json()
            return data if isinstance(data, dict) else None
        except httpx.HTTPError as err:
            logger.warning("proactive_classify_request_failed", error=err)
            return None

    def stamp_reply(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        reply_ts: str,
    ) -> bool:
        """Link an agent reply to its Slack ``reply_ts`` via the ADK server.

        POSTs to ``/internal/slack/reply-stamp`` which writes ``reply_ts`` onto
        the latest agent reply row in ``storage_messages`` for the session, so a
        later thumbs-up/down can target that exact row.

        Args:
            app_name: ADK app name that owns the session (the agent app name).
            user_id: ADK session user id (``thread-<channel_id>`` for Slack).
            session_id: ADK session id (the Slack ``thread_ts``).
            reply_ts: Slack ``ts`` of the agent reply just posted.

        Returns:
            ``True`` when the server acknowledged the stamp, ``False`` on any
            transport/HTTP error (best-effort — never raises).

        """
        url = f"{self.base_url}/internal/slack/reply-stamp"
        headers: dict[str, str] = {}
        if self._internal_service_token:
            headers[INTERNAL_SERVICE_TOKEN_HEADER] = self._internal_service_token
        payload = {
            "app_name": app_name,
            "user_id": user_id,
            "session_id": session_id,
            "reply_ts": reply_ts,
        }
        try:
            response = self._session_client.post(
                url,
                json=payload,
                headers=headers,
                timeout=15.0,
            )
            response.raise_for_status()
            return True
        except httpx.HTTPError as err:
            logger.warning("stamp_reply_request_failed", error=err)
            return False

    def submit_feedback(
        self,
        app_name: str,
        user_id: str,
        session_id: str,
        reply_ts: str,
        rating: str,
    ) -> bool:
        """Persist an agent-response rating via the ADK server.

        POSTs to ``/internal/slack/feedback`` which writes the rating to the
        ``feedback`` column of the ``storage_messages`` row previously stamped
        with ``reply_ts`` (see :meth:`stamp_reply`).

        Args:
            app_name: ADK app name that owns the session (the agent app name).
            user_id: ADK session user id (``thread-<channel_id>`` for Slack).
            session_id: ADK session id (the Slack ``thread_ts``).
            reply_ts: Slack ``ts`` of the agent reply being rated.
            rating: ``"good"`` or ``"bad"``.

        Returns:
            ``True`` when the server acknowledged the write, ``False`` on any
            transport/HTTP error (best-effort — never raises).

        """
        url = f"{self.base_url}/internal/slack/feedback"
        headers: dict[str, str] = {}
        if self._internal_service_token:
            headers[INTERNAL_SERVICE_TOKEN_HEADER] = self._internal_service_token
        payload = {
            "app_name": app_name,
            "user_id": user_id,
            "session_id": session_id,
            "reply_ts": reply_ts,
            "rating": rating,
        }
        try:
            response = self._session_client.post(
                url,
                json=payload,
                headers=headers,
                timeout=15.0,
            )
            response.raise_for_status()
            return True
        except httpx.HTTPError as err:
            logger.warning("submit_feedback_request_failed", error=err)
            return False

    def grant_access_request(
        self,
        request_id: str,
        actor_slack_id: str,
    ) -> dict:
        """Mark a posted Conductor access request as granted via the ADK server."""
        url = f"{self.base_url}/internal/slack/access-request/grant"
        headers: dict[str, str] = {}
        if self._internal_service_token:
            headers[INTERNAL_SERVICE_TOKEN_HEADER] = self._internal_service_token
        payload = {
            "request_id": request_id,
            "actor_slack_id": actor_slack_id,
        }
        try:
            response = self._session_client.post(
                url,
                json=payload,
                headers=headers,
                timeout=30.0,
            )
            if response.status_code == 403:
                return {"ok": False, "error": "forbidden"}
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as err:
            logger.warning("grant_access_request_request_failed", error=err)
            return {"ok": False, "error": "request_failed"}

    def resolve_access_request(
        self,
        request_id: str,
        decision: str,
        actor_slack_id: str,
        approval_dm_channel_id: str = "",
        approval_message_ts: str = "",
    ) -> dict:
        """Approve or deny a pending Conductor access request via the ADK server.

        Returns:
            Parsed JSON body from ``/internal/slack/access-request/resolve``,
            or ``{"ok": False, "error": "request_failed"}`` on transport errors.

        """
        url = f"{self.base_url}/internal/slack/access-request/resolve"
        headers: dict[str, str] = {}
        if self._internal_service_token:
            headers[INTERNAL_SERVICE_TOKEN_HEADER] = self._internal_service_token
        payload = {
            "request_id": request_id,
            "decision": decision,
            "actor_slack_id": actor_slack_id,
            "approval_dm_channel_id": approval_dm_channel_id,
            "approval_message_ts": approval_message_ts,
        }
        try:
            response = self._session_client.post(
                url,
                json=payload,
                headers=headers,
                timeout=30.0,
            )
            if response.status_code == 403:
                return {"ok": False, "error": "forbidden"}
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as err:
            logger.warning("resolve_access_request_request_failed", error=err)
            return {"ok": False, "error": "request_failed"}

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def close(self) -> None:
        """Close both HTTP clients and release all connections."""
        self._session_client.close()
        self._stream_client.close()
        logger.debug("adk_http_clients_closed")

    def __enter__(self) -> "ADKClient":
        """Enter the context manager.

        Returns:
            self for use in with statements

        """
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        """Exit the context manager and close the HTTP clients.

        Args:
            exc_type: Exception type if an exception occurred
            exc_val: Exception value if an exception occurred
            exc_tb: Exception traceback if an exception occurred

        """
        self.close()
