from __future__ import annotations

import asyncio
import base64
import copy
import inspect
import json
import random
import uuid
from datetime import UTC, date, datetime, timedelta
from enum import Enum
from typing import Any, cast, override

import httpx
from google.adk.errors.already_exists_error import AlreadyExistsError
from google.adk.errors.session_not_found_error import SessionNotFoundError
from google.adk.events.event import Event
from google.adk.sessions import Session, _session_util
from google.adk.sessions.base_session_service import (
    BaseSessionService,
    GetSessionConfig,
    ListSessionsResponse,
)
from google.adk.sessions.state import State
from postgrest.exceptions import APIError as PostgRESTAPIError
from pydantic import Field
from pydantic_core import PydanticSerializationError

from src.config.settings import settings
from src.logging import get_logger
from src.supabase.retry import _execute_with_retry, run_sync_supabase
from supabase import Client, create_client

logger = get_logger("google_adk." + __name__)

# Retry counts used by append_event's CAS loop — kept as module aliases for
# readability inside the method.  Values come from centralized settings.
MAX_APPEND_EVENT_RETRIES: int = settings.SUPABASE_APPEND_EVENT_MAX_RETRIES
_APPEND_EVENT_BACKOFF_BASE: float = settings.SUPABASE_APPEND_EVENT_CAS_BACKOFF_BASE


class _OptimisticConflict(Exception):
    """Internal: storage_sessions CAS lost; retry after backoff."""


_MAX_SANITIZE_DEPTH = 50


def _sanitize_for_json(obj: object, depth: int = 0) -> object:  # noqa: PLR0911
    """Recursively replace non-JSON-serializable values with a descriptive string.

    Guards against unawaited coroutines or other non-serializable objects that
    may end up in event data (e.g. a tool returning a dict that contains a
    coroutine object from a missing ``await``).  The replacement string is
    intentionally descriptive so the problem is visible in stored messages and
    searchable in logs.

    Common Python types that ``model_dump()`` (Python mode) may produce —
    ``datetime``, ``date``, ``bytes``, :class:`~enum.Enum`, and
    :class:`~uuid.UUID` — are converted to their natural JSON representations
    rather than being replaced with the sentinel string, to minimise data loss.
    """
    if depth > _MAX_SANITIZE_DEPTH:
        return "<truncated: max depth>"
    if obj is None or isinstance(obj, bool | int | float | str):
        return obj
    if inspect.iscoroutine(obj):
        logger.error(
            "Event serialization: found unawaited coroutine %r — replacing with "
            "sentinel string.  Check for a missing 'await' in the tool that produced "
            "this event.",
            obj,
        )
        obj.close()
        return (
            f"<non-serializable: coroutine {getattr(obj, '__qualname__', repr(obj))}>"
        )
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return base64.b64encode(obj).decode("ascii")
    if isinstance(obj, Enum):
        return _sanitize_for_json(obj.value, depth + 1)
    if isinstance(obj, uuid.UUID):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _sanitize_for_json(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_sanitize_for_json(item, depth + 1) for item in obj]
    if isinstance(obj, set):
        return [_sanitize_for_json(item, depth + 1) for item in sorted(obj, key=str)]
    try:
        json.dumps(obj)
        return obj
    except (TypeError, ValueError):
        return f"<non-serializable: {type(obj).__name__}>"


def _json_safe_state(state: dict[str, Any]) -> dict[str, Any]:
    """Coerce a state dict to JSON-serializable values for Supabase storage."""
    return cast(dict[str, Any], _sanitize_for_json(state))


def _next_update_time_iso(db_update_time_iso: str, event_time_iso: str) -> str:
    """Strictly advance past DB update_time so message unique index cannot collide.

    ``idx_storage_messages_session_event`` keys messages by
    ``(app_name, user_email, session_id, timestamp)`` where timestamp mirrors
    session ``update_time``.  Reusing an equal DB timestamp collides with the
    previous message; when the event is not newer, bump by 1 µs.
    """
    db_dt = datetime.fromisoformat(db_update_time_iso)
    event_dt = datetime.fromisoformat(event_time_iso)
    if event_dt > db_dt:
        return event_time_iso
    return (db_dt + timedelta(microseconds=1)).isoformat()


def _serialize_event_safe(event: Event) -> dict:
    """Serialize an Event to a JSON-compatible dict.

    First attempts the standard ``model_dump(mode='json')``.  If Pydantic raises
    a :class:`PydanticSerializationError` (e.g. because an unawaited coroutine
    landed in the event data), the function falls back to ``model_dump()`` (Python
    mode) and sanitizes the result so it can be stored without losing the entire
    event.
    """
    try:
        return event.model_dump(mode="json")
    except PydanticSerializationError as exc:
        logger.error(
            "append_event: model_dump(mode='json') failed — falling back to sanitized "
            "serialization.  Root cause: %s.  Check for missing 'await' in tool code.",
            exc,
        )
        raw = event.model_dump()
        return _sanitize_for_json(raw)


class CustomSession(Session):
    """Extended Session class with additional name field."""

    name: str | None = Field(default=None)
    """Optional human-readable name for the session."""


def _merge_state(
    app_state: dict[str, Any],
    user_state: dict[str, Any],
    session_state: dict[str, Any],
) -> dict[str, Any]:
    """Merge app, user, and session states into a single state dictionary."""
    merged_state = copy.deepcopy(session_state)
    for key, value in app_state.items():
        merged_state[State.APP_PREFIX + key] = value
    for key, value in user_state.items():
        merged_state[State.USER_PREFIX + key] = value
    return merged_state


class SupabaseSessionService(BaseSessionService):
    """A session service that uses Supabase for storage, matching DatabaseSessionService semantics.

    Requires the following tables in Supabase:
    - storage_apps
    - storage_sessions
    - storage_messages
    - storage_app_states
    - storage_user_states
    - storage_memories (optional; used by SupabaseMemoryService)
    """

    def __init__(
        self,
        supabase_url: str,
        supabase_api_key: str,
    ) -> None:
        """Initialize the Supabase session service."""
        self.supabase_url = supabase_url
        self.supabase_api_key = supabase_api_key
        self.supabase_client: Client = create_client(supabase_url, supabase_api_key)
        self._force_http1()

        # Lock to ensure thread-safe table verification
        self._table_creation_lock = asyncio.Lock()
        self._tables_prepared = False

    def _force_http1(self) -> None:
        """Downgrade the postgrest session from HTTP/2 to HTTP/1.1.

        postgrest-py creates its internal httpx.Client with ``http2=True`` by
        default.  Supabase's load balancer sends a GOAWAY frame (HTTP/2
        graceful shutdown, error_code=0) after processing a small fixed number
        of streams per connection.  httpcore's *synchronous* H2 pool does not
        transparently retry a request on a new connection when it receives
        GOAWAY — it raises ``RemoteProtocolError`` and the stale connection
        entry stays in the pool.  Every subsequent retry attempt re-acquires
        the same dead pool entry and fails with the same
        ``<ConnectionTerminated error_code:0 ...>`` error, regardless of the
        wait between retries.

        HTTP/1.1 has no GOAWAY concept.  After any connection error httpcore
        closes the bad socket and opens a fresh TCP connection for the next
        request automatically, so the existing retry logic works as intended.
        The performance trade-off is negligible: all calls in this service are
        sequential (each awaited individually), so HTTP/2 multiplexing provides
        no benefit.
        """
        try:
            old: httpx.Client = self.supabase_client.postgrest.session  # type: ignore[attr-defined]
            # postgrest-py defaults httpx's per-request timeout to 5s, which is too
            # tight under Supabase load and frequently triggers httpx.ReadTimeout.
            # Use the configured value instead (retries still cover timeouts, but a
            # saner default reduces the frequency of transient retries).
            timeout = httpx.Timeout(settings.SUPABASE_HTTP_TIMEOUT)
            self.supabase_client.postgrest.session = httpx.Client(  # type: ignore[attr-defined]
                base_url=str(old.base_url),
                headers=dict(old.headers),
                http2=False,
                follow_redirects=True,
                timeout=timeout,
            )
            old.close()
            logger.debug(
                "supabase: postgrest session downgraded to HTTP/1.1 (timeout=%.1fs)",
                settings.SUPABASE_HTTP_TIMEOUT,
            )
        except AttributeError as exc:
            logger.warning(
                "supabase: could not patch postgrest session to HTTP/1.1 (%s); "
                "HTTP/2 GOAWAY errors may still cause retry failures",
                exc,
            )

    async def _prepare_tables(self) -> None:
        """Ensure connection to Supabase is valid and tables exist."""
        if self._tables_prepared:
            return

        async with self._table_creation_lock:
            if self._tables_prepared:
                return
            try:
                # Lightweight check to ensure tables exist
                await _execute_with_retry(
                    self.supabase_client.table("storage_apps")
                    .select("app_name")
                    .limit(1)
                    .execute,
                    "prepare_tables:storage_apps",
                )
                await _execute_with_retry(
                    self.supabase_client.table("storage_sessions")
                    .select("id")
                    .limit(1)
                    .execute,
                    "prepare_tables:storage_sessions",
                )
                self._tables_prepared = True
            except Exception as e:
                logger.error("failed_to_verify_supabase_tables", error=e)
                raise RuntimeError(
                    "Supabase tables not found or connection failed."
                ) from e

    async def _ensure_storage_app(self, app_name: str) -> None:
        """Ensure a parent row exists in storage_apps for FK constraints."""
        existing = await _execute_with_retry(
            self.supabase_client.table("storage_apps")
            .select("app_name")
            .eq("app_name", app_name)
            .execute,
            "ensure_storage_app:check",
        )
        if not existing.data:
            try:
                await _execute_with_retry(
                    self.supabase_client.table("storage_apps")
                    .insert({"app_name": app_name})
                    .execute,
                    "ensure_storage_app:insert",
                )
            except PostgRESTAPIError as exc:
                if exc.code != "23505":
                    raise

    @override
    async def create_session(
        self,
        *,
        app_name: str,
        user_id: str,
        state: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> CustomSession:
        await self._prepare_tables()

        # 1. Validation and ID Generation
        if not session_id:
            session_id = str(uuid.uuid4())

        logger.info(
            "create_session_creating_session_for_app_name_user_email",
            session_id=session_id,
            app_name=app_name,
            user_id=user_id,
        )

        # Check existence
        existing = await _execute_with_retry(
            self.supabase_client.table("storage_sessions")
            .select("id")
            .eq("id", session_id)
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .execute,
        )
        if existing.data:
            logger.debug("create_session_session_already_exists", session_id=session_id)
            raise AlreadyExistsError(f"Session with id {session_id} already exists.")

        await self._ensure_storage_app(app_name)

        # 2. Fetch or Initialize App/User State
        # Fetch App State (global row: user_email = '')
        app_state_res = await _execute_with_retry(
            self.supabase_client.table("storage_app_states")
            .select("*")
            .eq("app_name", app_name)
            .eq("user_email", settings.STORAGE_GLOBAL_APP_USER_EMAIL)
            .execute,
        )
        storage_app_state = app_state_res.data[0] if app_state_res.data else None

        # Fetch User State
        user_state_res = await _execute_with_retry(
            self.supabase_client.table("storage_user_states")
            .select("*")
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .execute,
        )
        storage_user_state = user_state_res.data[0] if user_state_res.data else None

        # Initialize if missing
        if not storage_app_state:
            storage_app_state = {
                "app_name": app_name,
                "user_email": settings.STORAGE_GLOBAL_APP_USER_EMAIL,
                "state": {},
            }
            await _execute_with_retry(
                self.supabase_client.table("storage_app_states")
                .insert(storage_app_state)
                .execute,
            )

        if not storage_user_state:
            storage_user_state = {
                "app_name": app_name,
                "user_email": user_id,
                "state": {},
            }
            await _execute_with_retry(
                self.supabase_client.table("storage_user_states")
                .insert(storage_user_state)
                .execute,
            )

        # 3. Process State Deltas
        state_deltas = _session_util.extract_state_delta(state)
        app_state_delta = _json_safe_state(state_deltas["app"])
        user_state_delta = _json_safe_state(state_deltas["user"])
        session_state = _json_safe_state(state_deltas["session"])

        # Apply and Update App/User States
        if app_state_delta:
            storage_app_state["state"] = storage_app_state["state"] | app_state_delta
            await _execute_with_retry(
                self.supabase_client.table("storage_app_states")
                .update({"state": storage_app_state["state"]})
                .eq("app_name", app_name)
                .eq("user_email", settings.STORAGE_GLOBAL_APP_USER_EMAIL)
                .execute,
            )

        if user_state_delta:
            storage_user_state["state"] = storage_user_state["state"] | user_state_delta
            await _execute_with_retry(
                self.supabase_client.table("storage_user_states")
                .update({"state": storage_user_state["state"]})
                .eq("app_name", app_name)
                .eq("user_email", user_id)
                .execute,
            )

        # 4. Create Session
        now = datetime.now(UTC).isoformat()
        storage_session = {
            "app_name": app_name,
            "user_email": user_id,
            "id": session_id,
            "name": None,  # Name will be generated by LLM after first message
            "state": session_state,
            "create_time": now,
            "update_time": now,
        }

        try:
            result = await _execute_with_retry(
                self.supabase_client.table("storage_sessions")
                .insert(storage_session)
                .execute,
            )
        except PostgRESTAPIError as exc:
            # SELECT-then-INSERT race (overlapping pods, Slack retry after a
            # timed-out POST that actually committed). Same as the exists path.
            if exc.code == "23505":
                logger.debug(
                    "create_session_session_already_exists", session_id=session_id
                )
                raise AlreadyExistsError(
                    f"Session with id {session_id} already exists."
                ) from exc
            raise
        created_session_data = result.data[0]
        logger.info(
            "create_session_successfully_created_session", session_id=session_id
        )

        # 5. Merge and Return
        merged_state = _merge_state(
            storage_app_state["state"], storage_user_state["state"], session_state
        )

        return created_session_data_to_session(created_session_data, merged_state)

    @override
    async def get_session(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
        config: GetSessionConfig | None = None,
    ) -> CustomSession | None:
        await self._prepare_tables()

        # 1. Get Session
        session_res = await _execute_with_retry(
            self.supabase_client.table("storage_sessions")
            .select("*")
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .eq("id", session_id)
            .execute,
        )

        if not session_res.data:
            return None

        storage_session = session_res.data[0]

        # 2. Get Messages
        query = (
            self.supabase_client.table("storage_messages")
            .select("*")
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .eq("session_id", session_id)
        )

        if config and config.after_timestamp:
            after_dt = datetime.fromtimestamp(
                config.after_timestamp, tz=UTC
            ).isoformat()
            query = query.gte("timestamp", after_dt)

        # Order by timestamp desc for limiting, then we reverse for object construction
        query = query.order("timestamp", desc=True)

        if config and config.num_recent_events:
            query = query.limit(config.num_recent_events)

        messages_res = await _execute_with_retry(query.execute)
        # Messages come back newest first due to desc sort, reverse to chronological
        storage_messages = list(reversed(messages_res.data))

        # 3. Get States
        app_state_res = await _execute_with_retry(
            self.supabase_client.table("storage_app_states")
            .select("state")
            .eq("app_name", app_name)
            .eq("user_email", settings.STORAGE_GLOBAL_APP_USER_EMAIL)
            .execute,
        )
        user_state_res = await _execute_with_retry(
            self.supabase_client.table("storage_user_states")
            .select("state")
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .execute,
        )

        app_state = app_state_res.data[0]["state"] if app_state_res.data else {}
        user_state = user_state_res.data[0]["state"] if user_state_res.data else {}
        session_state = storage_session.get("state", {})

        merged_state = _merge_state(app_state, user_state, session_state)

        # 4. Convert to Objects
        events = [self._storage_message_to_event(m) for m in storage_messages]

        return created_session_data_to_session(storage_session, merged_state, events)

    @override
    async def list_sessions(
        self, *, app_name: str, user_id: str | None = None
    ) -> ListSessionsResponse:
        await self._prepare_tables()

        # 1. Query Sessions
        logger.info(
            "list_sessions_querying_for_app_name_user_email",
            app_name=app_name,
            user_id=user_id,
        )

        # Debug: Check what users exist for this app
        all_sessions_query = (
            self.supabase_client.table("storage_sessions")
            .select("user_email, id, update_time")
            .eq("app_name", app_name)
            .limit(10)
        )
        all_sessions_debug = (
            await _execute_with_retry(all_sessions_query.execute)
        ).data
        logger.info(
            "list_sessions_debug_all_sessions_for_app",
            app_name=app_name,
            all_sessions_debug=all_sessions_debug,
        )

        query = (
            self.supabase_client.table("storage_sessions")
            .select("*")
            .eq("app_name", app_name)
        )
        if user_id:
            query = query.eq("user_email", user_id)

        # Add order by to get most recent sessions first
        query = query.order("update_time", desc=True)

        results = (await _execute_with_retry(query.execute)).data
        logger.info(
            "list_sessions_found_sessions_in_database_for_user_email",
            len=len(results),
            user_id=user_id,
        )

        # 2. Fetch App State
        app_state_res = await _execute_with_retry(
            self.supabase_client.table("storage_app_states")
            .select("state")
            .eq("app_name", app_name)
            .eq("user_email", settings.STORAGE_GLOBAL_APP_USER_EMAIL)
            .execute,
        )
        app_state = app_state_res.data[0]["state"] if app_state_res.data else {}

        # 3. Fetch User States map
        user_states_map = {}
        if user_id:
            user_state_res = await _execute_with_retry(
                self.supabase_client.table("storage_user_states")
                .select("state")
                .eq("app_name", app_name)
                .eq("user_email", user_id)
                .execute,
            )
            if user_state_res.data:
                user_states_map[user_id] = user_state_res.data[0]["state"]
        else:
            # Fetch all user states for this app (Note: might be heavy for large apps)
            user_state_res = await _execute_with_retry(
                self.supabase_client.table("storage_user_states")
                .select("user_email, state")
                .eq("app_name", app_name)
                .execute,
            )
            for item in user_state_res.data:
                user_states_map[item["user_email"]] = item["state"]

        # 4. Build List
        sessions = []
        for storage_session in results:
            session_state = storage_session.get("state", {})
            user_state = user_states_map.get(storage_session["user_email"], {})
            merged_state = _merge_state(app_state, user_state, session_state)

            sessions.append(
                created_session_data_to_session(storage_session, merged_state)
            )

        # Cast to list[Session] for type compatibility (CustomSession extends Session)
        return ListSessionsResponse(sessions=cast(list[Session], sessions))

    @override
    async def get_user_state(self, *, app_name: str, user_id: str) -> dict[str, Any]:
        """Return user-scoped state without the ``user:`` prefix (ADK 2.8 contract)."""
        await self._prepare_tables()
        user_state_res = await _execute_with_retry(
            self.supabase_client.table("storage_user_states")
            .select("state")
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .execute,
            "get_user_state",
        )
        if not user_state_res.data:
            return {}
        state = user_state_res.data[0].get("state") or {}
        return dict(state)

    async def update_session_name(
        self, *, app_name: str, user_id: str, session_id: str, name: str
    ) -> None:
        """Update the name of a session.

        Args:
            app_name: The application name
            user_id: The user email address (stored in user_id parameter for API compatibility)
            session_id: The session ID to update
            name: The new name for the session

        """
        await self._prepare_tables()

        logger.info(
            "update_session_name_updating_session_name_to",
            session_id=session_id,
            name=name,
        )

        # Fetch the current update_time so we can include it explicitly in the
        # UPDATE payload. The DB trigger fires on every UPDATE and would otherwise
        # advance update_time to NOW(), making any in-memory session object that
        # was loaded before this call appear stale on the next append_event check.
        current_res = await _execute_with_retry(
            self.supabase_client.table("storage_sessions")
            .select("update_time")
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .eq("id", session_id)
            .execute,
        )

        if not current_res.data:
            logger.warning(
                "update_session_name_session_not_found", session_id=session_id
            )
            raise ValueError(f"Session {session_id} not found")

        current_update_time = current_res.data[0]["update_time"]

        result = await _execute_with_retry(
            self.supabase_client.table("storage_sessions")
            .update({"name": name, "update_time": current_update_time})
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .eq("id", session_id)
            .execute,
        )

        if not result.data:
            logger.warning(
                "update_session_name_session_not_found", session_id=session_id
            )
            raise ValueError(f"Session {session_id} not found")

        logger.info(
            "update_session_name_successfully_updated_session_name",
            session_id=session_id,
        )

    @override
    async def delete_session(
        self, app_name: str, user_id: str, session_id: str
    ) -> None:
        await self._prepare_tables()

        # Note: We rely on Supabase/Postgres Foreign Key Cascade to delete events
        await _execute_with_retry(
            self.supabase_client.table("storage_sessions")
            .delete()
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .eq("id", session_id)
            .execute,
        )

    def _apply_append_event_state_delta(
        self,
        session: Session,
        storage_session: dict[str, Any],
        event: Event,
    ) -> dict[str, Any] | None:
        """Apply app/user state deltas and return merged session-state delta."""
        if not event.actions or not event.actions.state_delta:
            return None
        state_deltas = _session_util.extract_state_delta(event.actions.state_delta)
        app_state_delta = _json_safe_state(state_deltas["app"])
        user_state_delta = _json_safe_state(state_deltas["user"])
        session_state_delta = _json_safe_state(state_deltas["session"])

        if app_state_delta:
            curr_app = (
                self.supabase_client.table("storage_app_states")
                .select("state")
                .eq("app_name", session.app_name)
                .eq("user_email", settings.STORAGE_GLOBAL_APP_USER_EMAIL)
                .execute()
            )
            if curr_app.data:
                new_app_state = curr_app.data[0]["state"] | app_state_delta
                self.supabase_client.table("storage_app_states").update(
                    {"state": new_app_state}
                ).eq("app_name", session.app_name).eq(
                    "user_email", settings.STORAGE_GLOBAL_APP_USER_EMAIL
                ).execute()
            else:
                self.supabase_client.table("storage_app_states").insert(
                    {
                        "app_name": session.app_name,
                        "user_email": settings.STORAGE_GLOBAL_APP_USER_EMAIL,
                        "state": app_state_delta,
                    }
                ).execute()

        if user_state_delta:
            curr_user = (
                self.supabase_client.table("storage_user_states")
                .select("state")
                .eq("app_name", session.app_name)
                .eq("user_email", session.user_id)
                .execute()
            )
            if curr_user.data:
                new_user_state = curr_user.data[0]["state"] | user_state_delta
                self.supabase_client.table("storage_user_states").update(
                    {"state": new_user_state}
                ).eq("app_name", session.app_name).eq(
                    "user_email", session.user_id
                ).execute()
            else:
                self.supabase_client.table("storage_user_states").insert(
                    {
                        "app_name": session.app_name,
                        "user_email": session.user_id,
                        "state": user_state_delta,
                    }
                ).execute()

        if session_state_delta:
            return storage_session.get("state", {}) | session_state_delta
        return None

    def _persist_append_event(
        self,
        session: Session,
        event: Event,
        message_data: dict,
        event_time_iso: str,
    ) -> str:
        """Persist one append_event DB attempt (blocking PostgREST I/O).

        Returns the stored ``update_time`` ISO string on success.
        Raises :class:`_OptimisticConflict` when the CAS update loses.
        """
        # 1. Fetch current session from DB
        session_res = (
            self.supabase_client.table("storage_sessions")
            .select("*")
            .eq("app_name", session.app_name)
            .eq("user_email", session.user_id)
            .eq("id", session.id)
            .execute()
        )

        if not session_res.data:
            logger.error("append_event_session_not_found_in_database", id=session.id)
            raise SessionNotFoundError(f"Session {session.id} not found.")

        storage_session = session_res.data[0]
        db_update_time = datetime.fromisoformat(
            storage_session["update_time"]
        ).timestamp()

        # Refresh on conflict: if DB is newer, update in-memory session and retry
        if db_update_time > session.last_update_time:
            logger.warning(
                "append_event: Session %s in-memory last_update_time (%s) is behind DB "
                "update_time (%s) — refreshing in-memory timestamp and continuing.",
                session.id,
                f"{datetime.fromtimestamp(session.last_update_time, UTC):%Y-%m-%d %H:%M:%S}",
                f"{datetime.fromtimestamp(db_update_time, UTC):%Y-%m-%d %H:%M:%S}",
            )
            session.last_update_time = db_update_time

        # Strictly advance update_time past DB so storage_messages unique
        # index (app_name, user_email, session_id, timestamp) cannot collide.
        db_update_time_iso = storage_session["update_time"]
        update_time_iso = _next_update_time_iso(db_update_time_iso, event_time_iso)

        # 2. Apply app/user state delta and compute merged session state.
        new_session_state = self._apply_append_event_state_delta(
            session, storage_session, event
        )

        # 3. Optimistic update: atomically advance session fields only
        #    if row is unchanged.  count="exact" makes PostgREST
        #    return a Content-Range header with the actual number of
        #    rows affected.  This is the reliable success indicator
        #    because the BEFORE UPDATE trigger may rewrite update_time
        #    to NOW(), causing PostgREST to re-filter the RETURNING
        #    result against the original WHERE predicates and return
        #    an empty data list even though the row *was* updated.
        session_update_payload: dict[str, Any] = {"update_time": update_time_iso}
        if new_session_state is not None:
            session_update_payload["state"] = new_session_state

        updated_session_res = (
            self.supabase_client.table("storage_sessions")
            .update(session_update_payload, count="exact")
            .eq("id", session.id)
            .eq("app_name", session.app_name)
            .eq("user_email", session.user_id)
            .eq("update_time", storage_session["update_time"])
            .execute()
        )

        cas_succeeded = bool(updated_session_res.data) or (
            updated_session_res.count is not None and updated_session_res.count > 0
        )

        if not cas_succeeded:
            raise _OptimisticConflict(
                "Session was updated by another request; retrying"
            )

        # Resolve the actual stored update_time before insert so the
        # message timestamp matches the session row (trigger may rewrite
        # to NOW() and empty RETURNING via PostgREST re-filtering).
        if updated_session_res.data:
            stored_update_time_iso = updated_session_res.data[0]["update_time"]
        else:
            re_read_res = (
                self.supabase_client.table("storage_sessions")
                .select("update_time")
                .eq("id", session.id)
                .eq("app_name", session.app_name)
                .eq("user_email", session.user_id)
                .execute()
            )
            stored_update_time_iso = re_read_res.data[0]["update_time"]

        # 4. Store Message (serialization pre-computed before retry loop)
        storage_message = {
            "id": str(uuid.uuid4()),
            "app_name": session.app_name,
            "user_email": session.user_id,
            "session_id": session.id,
            "timestamp": stored_update_time_iso,
            "message_data": message_data,
        }
        self.supabase_client.table("storage_messages").insert(storage_message).execute()
        logger.debug(
            "append_event_successfully_saved_message_to_storage_messages_",
            id=session.id,
        )
        return stored_update_time_iso

    @override
    async def append_event(self, session: Session, event: Event) -> Event:
        await self._prepare_tables()

        if event.partial:
            return event

        # ADK 2.8: apply temp-scoped state to the in-memory session BEFORE
        # trimming, so later agents in the same invocation can read
        # output_key='temp:...' values. Persist the trimmed event only.
        self._apply_temp_state(session, event)
        event = self._trim_temp_delta_state(event)

        logger.debug(
            "append_event_appending_event_to_session_for_app_name_user_em",
            id=session.id,
            app_name=session.app_name,
            user_id=session.user_id,
        )

        # Pre-compute event serialization before touching the database.
        # If the event cannot be serialised we raise immediately — no DB state is
        # modified, which prevents the partial-update hazard where the session row
        # advances its update_time but the matching message row is never written.
        message_data = _serialize_event_safe(event)

        # Capture event timestamp once; the actual DB update_time is chosen per-attempt
        # to always move strictly forward past the current DB time (never reuse).
        event_time_iso = datetime.fromtimestamp(event.timestamp, UTC).isoformat()
        last_error: Exception | None = None

        for attempt in range(MAX_APPEND_EVENT_RETRIES):
            try:
                # Off the event loop: each attempt can block for up to
                # SUPABASE_HTTP_TIMEOUT per PostgREST call; running sync httpx
                # here froze conductor-server and caused Slack ensure_session connect
                # timeouts.
                stored_update_time_iso = await run_sync_supabase(
                    lambda: self._persist_append_event(
                        session, event, message_data, event_time_iso
                    )
                )

                session.last_update_time = datetime.fromisoformat(
                    stored_update_time_iso
                ).timestamp()

                await super().append_event(session=session, event=event)
                return event

            except _OptimisticConflict as e:
                backoff = _APPEND_EVENT_BACKOFF_BASE * (2**attempt) + random.uniform(
                    0, _APPEND_EVENT_BACKOFF_BASE
                )  # nosec B311
                logger.info(
                    "append_event: Optimistic update lost for session %s "
                    "(attempt %d/%d) — retrying in %.3fs",
                    session.id,
                    attempt + 1,
                    MAX_APPEND_EVENT_RETRIES,
                    backoff,
                )
                last_error = e
                await asyncio.sleep(backoff)
                continue
            except PydanticSerializationError:
                # Serialization errors are not caused by concurrency — retrying
                # will never help.  Re-raise immediately so the caller gets a
                # clear error rather than "Failed after N attempts".
                raise
            except ValueError as e:
                if "not found" in str(e).lower():
                    raise
                last_error = e
                continue
            except PostgRESTAPIError as e:
                # Unique violation on storage_messages timestamp: re-fetch +
                # strict advance on next loop iteration (do not reuse same key).
                # PostgREST exposes the Postgres code ("23505"), not HTTP status.
                if e.code == "23505":
                    backoff = _APPEND_EVENT_BACKOFF_BASE * (
                        2**attempt
                    ) + random.uniform(0, _APPEND_EVENT_BACKOFF_BASE)  # nosec B311
                    logger.warning(
                        "append_event: Unique constraint collision on attempt %d/%d "
                        "for session %s (retrying with strict time advance in %.3fs): %s",
                        attempt + 1,
                        MAX_APPEND_EVENT_RETRIES,
                        session.id,
                        backoff,
                        e.message,
                    )
                    last_error = e
                    await asyncio.sleep(backoff)
                    continue
                # Re-raise immediately for non-retryable client errors (4xx)
                if e.code and str(e.code).startswith("4"):
                    raise
                backoff = settings.SUPABASE_BACKOFF_BASE * (
                    2**attempt
                ) + random.uniform(  # nosec B311
                    0, settings.SUPABASE_BACKOFF_BASE
                )
                logger.warning(
                    "append_event: Transient Supabase error on attempt %d/%d for session %s "
                    "(retrying in %.3fs): %s",
                    attempt + 1,
                    MAX_APPEND_EVENT_RETRIES,
                    session.id,
                    backoff,
                    e.message,
                )
                last_error = e
                await asyncio.sleep(backoff)
                continue
            except (
                OSError,
                httpx.RemoteProtocolError,
                httpx.NetworkError,
                httpx.TimeoutException,
            ) as e:
                # Transient network errors such as DNS resolution failure, connection
                # reset, an HTTP/2 GOAWAY frame (ConnectionTerminated) from Supabase
                # closing a long-lived connection, or a read/connect/write/pool timeout
                # when Supabase is under load.  httpx opens a fresh connection
                # automatically on the next attempt.
                backoff = settings.SUPABASE_BACKOFF_BASE * (
                    2**attempt
                ) + random.uniform(  # nosec B311
                    0, settings.SUPABASE_BACKOFF_BASE
                )
                logger.warning(
                    "append_event: Transient network error on attempt %d/%d for session %s "
                    "(retrying in %.3fs): %s",
                    attempt + 1,
                    MAX_APPEND_EVENT_RETRIES,
                    session.id,
                    backoff,
                    e,
                )
                last_error = e
                await asyncio.sleep(backoff)
                continue
        raise ValueError(
            f"Failed to append event to session {session.id} after "
            f"{MAX_APPEND_EVENT_RETRIES} attempts. Last error: {last_error}"
        ) from last_error

    async def stamp_slack_reply(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
        slack_message_ts: str,
    ) -> bool:
        """Link the agent's latest reply in a session to a Slack message ts.

        The Slack ``reply_ts`` is only known after the bot posts the reply, so it
        cannot be written when the event is appended.  This stamps it onto the
        most recent model-authored message in the session that is not yet linked,
        giving a stable correlation key for a later thumbs-up/down.

        Returns ``True`` when a row was stamped, ``False`` when no candidate row
        exists.
        """
        if not (app_name and user_id and session_id and slack_message_ts):
            return False

        select_res = await _execute_with_retry(
            self.supabase_client.table("storage_messages")
            .select("timestamp")
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .eq("session_id", session_id)
            .eq("message_data->content->>role", "model")
            .is_("slack_message_ts", "null")
            .order("timestamp", desc=True)
            .limit(1)
            .execute,
            context="stamp_slack_reply.select",
        )
        rows = getattr(select_res, "data", None) or []
        if not rows:
            logger.warning(
                "stamp_slack_reply_no_candidate_row",
                app_name=app_name,
                session_id=session_id,
            )
            return False

        target_timestamp = rows[0]["timestamp"]
        update_res = await _execute_with_retry(
            self.supabase_client.table("storage_messages")
            .update({"slack_message_ts": slack_message_ts})
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .eq("session_id", session_id)
            .eq("timestamp", target_timestamp)
            .execute,
            context="stamp_slack_reply.update",
        )
        stamped = bool(getattr(update_res, "data", None))
        logger.info(
            "stamp_slack_reply",
            app_name=app_name,
            session_id=session_id,
            slack_message_ts=slack_message_ts,
            stamped=stamped,
        )
        return stamped

    async def update_message_feedback(
        self,
        *,
        app_name: str,
        user_id: str,
        session_id: str,
        slack_message_ts: str,
        rating: str,
    ) -> bool:
        """Persist a thumbs-up/down rating on the reply linked to a Slack message.

        Updates the ``feedback`` column of the ``storage_messages`` row previously
        tagged (via :meth:`stamp_slack_reply`) with ``slack_message_ts``.

        Returns ``True`` when a row was updated, ``False`` otherwise (e.g. the
        reply was never stamped).  Raises ``ValueError`` for an invalid rating.
        """
        if rating not in ("good", "bad"):
            raise ValueError("rating must be 'good' or 'bad'")
        if not (app_name and user_id and session_id and slack_message_ts):
            return False

        update_res = await _execute_with_retry(
            self.supabase_client.table("storage_messages")
            .update({"feedback": rating})
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .eq("session_id", session_id)
            .eq("slack_message_ts", slack_message_ts)
            .execute,
            context="update_message_feedback",
        )
        updated = bool(getattr(update_res, "data", None))
        logger.info(
            "update_message_feedback",
            app_name=app_name,
            session_id=session_id,
            slack_message_ts=slack_message_ts,
            rating=rating,
            updated=updated,
        )
        return updated

    def _storage_message_to_event(self, storage_message: dict[str, Any]) -> Event:
        """Convert a storage message dict to an Event object."""
        # The 'message_data' column stores the JSON dump of the event
        message_data = storage_message["message_data"]
        return Event.model_validate(message_data)


def created_session_data_to_session(
    data: dict[str, Any],
    merged_state: dict[str, Any],
    events: list[Event] | None = None,
) -> CustomSession:
    """Helper to convert Supabase result dict to CustomSession object."""
    return CustomSession(
        app_name=data["app_name"],
        user_id=data["user_email"],
        id=data["id"],
        state=merged_state,
        events=events or [],
        last_update_time=datetime.fromisoformat(data["update_time"]).timestamp(),
        name=data.get("name"),
    )
