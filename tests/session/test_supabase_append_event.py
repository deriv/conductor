"""Unit tests for SupabaseSessionService.append_event refresh-on-conflict and optimistic update."""

import base64
import enum
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from postgrest.exceptions import APIError as PostgRESTAPIError
from pydantic_core import PydanticSerializationError

from src.config.settings import settings
from src.session.supabase import (
    MAX_APPEND_EVENT_RETRIES,
    SupabaseSessionService,
    _next_update_time_iso,
    _sanitize_for_json,
    _serialize_event_safe,
)

MIN_RETRIES_FOR_OPTIMISTIC_LOOP = 2


@pytest.fixture
def mock_supabase_client():
    """Build a mock Supabase client that supports append_event flow."""
    client = MagicMock(spec=["table"])

    # Storage session row: DB has newer update_time than in-memory (stale scenario)
    db_update_time = datetime(2025, 3, 9, 12, 1, 0, tzinfo=UTC)
    storage_session = {
        "app_name": "test_app",
        "user_email": "user@example.com",
        "id": "session-123",
        "name": None,
        "state": {},
        "update_time": db_update_time.isoformat(),
    }
    session_res = MagicMock()
    session_res.data = [storage_session]

    # Updated row after optimistic update
    new_update_time = datetime(2025, 3, 9, 12, 2, 0, tzinfo=UTC)
    updated_row = {**storage_session, "update_time": new_update_time.isoformat()}
    update_res = MagicMock()
    update_res.data = [updated_row]
    update_res.count = 1

    # Chained builders for storage_sessions
    select_builder = MagicMock()
    select_builder.eq = MagicMock(return_value=select_builder)
    select_builder.execute = MagicMock(return_value=session_res)

    update_builder = MagicMock()
    update_builder.eq = MagicMock(return_value=update_builder)
    update_builder.execute = MagicMock(return_value=update_res)

    sessions_table = MagicMock()
    sessions_table.select = MagicMock(return_value=select_builder)
    sessions_table.update = MagicMock(return_value=update_builder)

    # storage_messages insert
    insert_builder = MagicMock()
    insert_builder.execute = MagicMock(return_value=None)
    messages_table = MagicMock()
    messages_table.insert = MagicMock(return_value=insert_builder)

    def table(name):
        if name == "storage_sessions":
            return sessions_table
        if name == "storage_messages":
            return messages_table
        return MagicMock()

    client.table = MagicMock(side_effect=table)
    return client


@pytest.fixture
def session_with_stale_time():
    """Session object with last_update_time older than DB."""
    s = SimpleNamespace()
    s.id = "session-123"
    s.app_name = "test_app"
    s.user_id = "user@example.com"
    # Older than DB's update_time (2025-03-09 12:01:00)
    s.last_update_time = datetime(2025, 3, 9, 12, 0, 0, tzinfo=UTC).timestamp()
    return s


@pytest.fixture
def minimal_event():
    """Minimal event-like object for append_event."""
    e = SimpleNamespace()
    e.partial = False
    e.timestamp = datetime(2025, 3, 9, 12, 2, 0, tzinfo=UTC).timestamp()
    e.actions = None  # no state_delta
    e.model_dump = MagicMock(return_value={"id": "evt-1", "timestamp": e.timestamp})
    return e


@pytest.mark.asyncio
async def test_append_event_refreshes_on_stale_and_succeeds(
    mock_supabase_client,
    session_with_stale_time,
    minimal_event,
) -> None:
    """When DB has newer update_time, in-memory session is refreshed and append succeeds."""
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service.supabase_client = mock_supabase_client
    service._tables_prepared = True

    with (
        patch.object(
            service,
            "_trim_temp_delta_state",
            return_value=minimal_event,
        ),
        patch(
            "src.session.supabase.BaseSessionService.append_event",
            new_callable=AsyncMock,
            return_value=minimal_event,
        ),
    ):
        result = await service.append_event(
            session_with_stale_time,
            minimal_event,
        )

    assert result is minimal_event  # nosec
    # After successful append, session.last_update_time is set from optimistic update result
    new_ts = datetime(2025, 3, 9, 12, 2, 0, tzinfo=UTC).timestamp()
    assert session_with_stale_time.last_update_time == new_ts  # nosec


def test_max_append_event_retries_constant() -> None:
    """MAX_APPEND_EVENT_RETRIES is set for optimistic retry loop."""
    assert MAX_APPEND_EVENT_RETRIES >= MIN_RETRIES_FOR_OPTIMISTIC_LOOP  # nosec


@pytest.mark.asyncio
async def test_append_event_updates_state_and_timestamp_atomically() -> None:
    """Session state delta is persisted in the same optimistic update as update_time."""
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True

    client = MagicMock(spec=["table"])

    db_update_time = datetime(2025, 3, 9, 12, 1, 0, tzinfo=UTC)
    event_time = datetime(2025, 3, 9, 12, 2, 0, tzinfo=UTC)
    storage_session = {
        "app_name": "test_app",
        "user_email": "user@example.com",
        "id": "session-123",
        "name": None,
        "state": {"existing": "state"},
        "update_time": db_update_time.isoformat(),
    }
    session_res = MagicMock()
    session_res.data = [storage_session]

    updated_row = {
        **storage_session,
        "state": {"existing": "state", "new_key": "new_value"},
        "update_time": event_time.isoformat(),
    }
    update_res = MagicMock()
    update_res.data = [updated_row]
    update_res.count = 1

    sessions_select_builder = MagicMock()
    sessions_select_builder.eq = MagicMock(return_value=sessions_select_builder)
    sessions_select_builder.execute = MagicMock(return_value=session_res)

    sessions_update_builder = MagicMock()
    sessions_update_builder.eq = MagicMock(return_value=sessions_update_builder)
    sessions_update_builder.execute = MagicMock(return_value=update_res)

    sessions_table = MagicMock()
    sessions_table.select = MagicMock(return_value=sessions_select_builder)
    sessions_table.update = MagicMock(return_value=sessions_update_builder)

    messages_insert_builder = MagicMock()
    messages_insert_builder.execute = MagicMock(return_value=None)
    messages_table = MagicMock()
    messages_table.insert = MagicMock(return_value=messages_insert_builder)

    def table(name):
        if name == "storage_sessions":
            return sessions_table
        if name == "storage_messages":
            return messages_table
        return MagicMock()

    client.table = MagicMock(side_effect=table)
    service.supabase_client = client

    session = SimpleNamespace(
        id="session-123",
        app_name="test_app",
        user_id="user@example.com",
        last_update_time=datetime(2025, 3, 9, 12, 0, 0, tzinfo=UTC).timestamp(),
    )
    event = SimpleNamespace(
        partial=False,
        timestamp=event_time.timestamp(),
        actions=SimpleNamespace(state_delta={"session:new_key": "new_value"}),
        model_dump=MagicMock(
            return_value={"id": "evt-state", "timestamp": event_time.timestamp()}
        ),
    )

    with (
        patch.object(service, "_trim_temp_delta_state", return_value=event),
        patch(
            "src.session.supabase._session_util.extract_state_delta",
            return_value={"app": {}, "user": {}, "session": {"new_key": "new_value"}},
        ),
        patch(
            "src.session.supabase.BaseSessionService.append_event",
            new_callable=AsyncMock,
            return_value=event,
        ),
    ):
        result = await service.append_event(session, event)

    assert result is event  # nosec
    sessions_table.update.assert_called_once_with(
        {
            "update_time": event_time.isoformat(),
            "state": {"existing": "state", "new_key": "new_value"},
        },
        count="exact",
    )


@pytest.mark.asyncio
async def test_append_event_sanitizes_non_json_serializable_session_state_delta() -> (
    None
):
    """Session state deltas must be JSON-safe before the Supabase update payload is built."""
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True

    client = MagicMock(spec=["table"])
    db_update_time = datetime(2025, 3, 9, 12, 1, 0, tzinfo=UTC)
    event_time = datetime(2025, 3, 9, 12, 2, 0, tzinfo=UTC)
    raw_ts = datetime(2025, 1, 1, tzinfo=UTC)
    storage_session = {
        "app_name": "test_app",
        "user_email": "user@example.com",
        "id": "session-123",
        "name": None,
        "state": {},
        "update_time": db_update_time.isoformat(),
    }

    sessions_select_builder = MagicMock()
    sessions_select_builder.eq = MagicMock(return_value=sessions_select_builder)
    sessions_select_builder.execute = MagicMock(
        return_value=MagicMock(data=[storage_session])
    )

    sessions_update_builder = MagicMock()
    sessions_update_builder.eq = MagicMock(return_value=sessions_update_builder)
    sessions_update_builder.execute = MagicMock(
        return_value=MagicMock(
            data=[{**storage_session, "update_time": event_time.isoformat()}],
            count=1,
        )
    )

    sessions_table = MagicMock()
    sessions_table.select = MagicMock(return_value=sessions_select_builder)
    sessions_table.update = MagicMock(return_value=sessions_update_builder)

    messages_insert_builder = MagicMock()
    messages_insert_builder.execute = MagicMock(return_value=MagicMock())
    messages_table = MagicMock()
    messages_table.insert = MagicMock(return_value=messages_insert_builder)

    def table(name):
        if name == "storage_sessions":
            return sessions_table
        if name == "storage_messages":
            return messages_table
        return MagicMock()

    client.table = MagicMock(side_effect=table)
    service.supabase_client = client

    session = SimpleNamespace(
        id="session-123",
        app_name="test_app",
        user_id="user@example.com",
        last_update_time=datetime(2025, 3, 9, 12, 0, 0, tzinfo=UTC).timestamp(),
    )
    event = SimpleNamespace(
        partial=False,
        timestamp=event_time.timestamp(),
        actions=SimpleNamespace(state_delta={"session:ts": raw_ts}),
        model_dump=MagicMock(return_value={"id": "evt-ts"}),
    )

    with (
        patch.object(service, "_trim_temp_delta_state", return_value=event),
        patch(
            "src.session.supabase._session_util.extract_state_delta",
            return_value={"app": {}, "user": {}, "session": {"ts": raw_ts}},
        ),
        patch(
            "src.session.supabase.BaseSessionService.append_event",
            new_callable=AsyncMock,
            return_value=event,
        ),
    ):
        await service.append_event(session, event)

    sessions_table.update.assert_called_once()
    update_payload = sessions_table.update.call_args[0][0]
    assert update_payload["state"]["ts"] == raw_ts.isoformat()  # nosec


@pytest.mark.asyncio
async def test_append_event_succeeds_when_trigger_refilters_returning() -> None:
    """CAS succeeds via count when BEFORE trigger causes PostgREST to return empty data.

    Scenario: The BEFORE UPDATE trigger rewrites update_time to NOW().
    PostgREST re-filters the RETURNING result against the original WHERE
    predicates, so data comes back empty even though the row WAS updated.
    The count header (Content-Range) still reports 1 affected row, so
    our code should detect success and fall back to a re-read.
    """
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True

    client = MagicMock(spec=["table"])

    db_update_time = datetime(2025, 3, 9, 12, 1, 0, tzinfo=UTC)
    event_time = datetime(2025, 3, 9, 12, 2, 0, tzinfo=UTC)
    trigger_time = datetime(2025, 3, 9, 12, 2, 5, tzinfo=UTC)

    storage_session = {
        "app_name": "test_app",
        "user_email": "user@example.com",
        "id": "session-trigger",
        "name": None,
        "state": {"old": "state"},
        "update_time": db_update_time.isoformat(),
    }
    session_res = MagicMock()
    session_res.data = [storage_session]

    # Trigger re-filter scenario: data is EMPTY but count is 1
    update_res = MagicMock()
    update_res.data = []
    update_res.count = 1

    # Re-read returns the trigger-written update_time
    re_read_res = MagicMock()
    re_read_res.data = [{"update_time": trigger_time.isoformat()}]

    sessions_select_builder = MagicMock()
    sessions_select_builder.eq = MagicMock(return_value=sessions_select_builder)
    sessions_select_builder.execute = MagicMock(side_effect=[session_res, re_read_res])

    sessions_update_builder = MagicMock()
    sessions_update_builder.eq = MagicMock(return_value=sessions_update_builder)
    sessions_update_builder.execute = MagicMock(return_value=update_res)

    sessions_table = MagicMock()
    sessions_table.select = MagicMock(return_value=sessions_select_builder)
    sessions_table.update = MagicMock(return_value=sessions_update_builder)

    messages_insert_builder = MagicMock()
    messages_insert_builder.execute = MagicMock(return_value=None)
    messages_table = MagicMock()
    messages_table.insert = MagicMock(return_value=messages_insert_builder)

    def table(name):
        if name == "storage_sessions":
            return sessions_table
        if name == "storage_messages":
            return messages_table
        return MagicMock()

    client.table = MagicMock(side_effect=table)
    service.supabase_client = client

    session = SimpleNamespace(
        id="session-trigger",
        app_name="test_app",
        user_id="user@example.com",
        last_update_time=datetime(2025, 3, 9, 12, 0, 0, tzinfo=UTC).timestamp(),
    )
    event = SimpleNamespace(
        partial=False,
        timestamp=event_time.timestamp(),
        actions=SimpleNamespace(state_delta={"session:key": "val"}),
        model_dump=MagicMock(
            return_value={"id": "evt-trigger", "timestamp": event_time.timestamp()}
        ),
    )

    with (
        patch.object(service, "_trim_temp_delta_state", return_value=event),
        patch(
            "src.session.supabase._session_util.extract_state_delta",
            return_value={"app": {}, "user": {}, "session": {"key": "val"}},
        ),
        patch(
            "src.session.supabase.BaseSessionService.append_event",
            new_callable=AsyncMock,
            return_value=event,
        ),
    ):
        result = await service.append_event(session, event)

    assert result is event  # nosec
    # last_update_time should reflect the trigger-written time from re-read
    assert session.last_update_time == trigger_time.timestamp()  # nosec
    # Message timestamp must use the re-read (trigger) time, not the pre-CAS candidate
    insert_payload = messages_table.insert.call_args[0][0]
    assert insert_payload["timestamp"] == trigger_time.isoformat()  # nosec
    # The CAS update was called exactly once (no retries needed)
    sessions_table.update.assert_called_once()
    # A re-read was performed (2 selects total: initial fetch + re-read)
    assert sessions_select_builder.execute.call_count == 2  # nosec


# ---------------------------------------------------------------------------
# _sanitize_for_json unit tests
# ---------------------------------------------------------------------------


def test_sanitize_for_json_passes_through_primitives() -> None:
    assert _sanitize_for_json(None) is None  # nosec
    assert _sanitize_for_json(True) is True  # nosec
    assert _sanitize_for_json(42) == 42  # nosec
    assert _sanitize_for_json(3.14) == 3.14  # nosec
    assert _sanitize_for_json("hello") == "hello"  # nosec


def test_sanitize_for_json_handles_coroutine() -> None:
    """An unawaited coroutine is replaced with a descriptive sentinel string."""

    async def _dummy() -> None:
        pass

    coro = _dummy()
    result = _sanitize_for_json(coro)
    assert isinstance(result, str)  # nosec
    assert "coroutine" in result  # nosec
    assert "_dummy" in result  # nosec
    # The coroutine should have been closed to avoid ResourceWarning
    assert coro.cr_frame is None  # nosec


def test_sanitize_for_json_handles_datetime() -> None:
    dt = datetime(2025, 6, 15, 10, 30, 0, tzinfo=UTC)
    assert _sanitize_for_json(dt) == dt.isoformat()  # nosec


def test_sanitize_for_json_handles_date() -> None:
    d = date(2025, 6, 15)
    assert _sanitize_for_json(d) == d.isoformat()  # nosec


def test_sanitize_for_json_handles_bytes() -> None:
    raw = b"\x00\x01\x02\xff"
    result = _sanitize_for_json(raw)
    assert result == base64.b64encode(raw).decode("ascii")  # nosec


def test_sanitize_for_json_handles_enum() -> None:
    class Colour(enum.Enum):
        RED = "red"

    assert _sanitize_for_json(Colour.RED) == "red"  # nosec


def test_sanitize_for_json_handles_uuid() -> None:
    uid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert _sanitize_for_json(uid) == str(uid)  # nosec


def test_sanitize_for_json_handles_nested_dict_with_coroutine() -> None:
    """Coroutine buried inside a nested dict is replaced; siblings are preserved."""

    async def _inner() -> None:
        pass

    coro = _inner()
    payload = {"ok": "value", "nested": {"bad": coro, "good": 1}}
    result = _sanitize_for_json(payload)
    assert result["ok"] == "value"  # nosec
    assert result["nested"]["good"] == 1  # nosec
    assert "coroutine" in result["nested"]["bad"]  # nosec


def test_sanitize_for_json_handles_list_and_tuple() -> None:
    data = [1, "two", datetime(2025, 1, 1, tzinfo=UTC)]
    result = _sanitize_for_json(data)
    assert result == [1, "two", "2025-01-01T00:00:00+00:00"]  # nosec


def test_sanitize_for_json_handles_set() -> None:
    """Sets are converted to sorted lists."""
    result = _sanitize_for_json({1, 2, 3})
    assert sorted(result) == [1, 2, 3]  # nosec


def test_sanitize_for_json_depth_limit() -> None:
    """Deeply nested structures are truncated gracefully."""
    # Build a dict nested 60 levels deep (exceeds _MAX_SANITIZE_DEPTH = 50)
    obj: dict = {}
    node = obj
    for _ in range(60):
        node["x"] = {}
        node = node["x"]
    node["leaf"] = "value"
    result = _sanitize_for_json(obj)
    # The guard fires at depth > 50, so the dict at depth 50 is still processed
    # (its "x" child is what becomes the sentinel).  Navigate 51 levels to reach it.
    cursor = result
    for _ in range(51):
        cursor = cursor["x"]
    assert cursor == "<truncated: max depth>"  # nosec


def test_sanitize_for_json_unknown_type_returns_sentinel() -> None:
    class _Opaque:
        pass

    result = _sanitize_for_json(_Opaque())
    assert result == "<non-serializable: _Opaque>"  # nosec


# ---------------------------------------------------------------------------
# _serialize_event_safe unit tests
# ---------------------------------------------------------------------------


def test_serialize_event_safe_happy_path() -> None:
    """model_dump(mode='json') result is returned as-is when it succeeds."""
    event = SimpleNamespace()
    expected = {"id": "evt-1", "foo": "bar"}
    event.model_dump = MagicMock(return_value=expected)
    assert _serialize_event_safe(event) is expected  # nosec
    event.model_dump.assert_called_once_with(mode="json")


def test_serialize_event_safe_fallback_on_pydantic_error() -> None:
    """On PydanticSerializationError the function falls back to model_dump() + sanitize."""

    async def _coro() -> None:
        pass

    coro = _coro()

    def model_dump_side_effect(*args, **kwargs):
        if kwargs.get("mode") == "json":
            raise PydanticSerializationError(
                "Unable to serialize unknown type: <class 'coroutine'>"
            )
        # Python-mode dump returns a raw dict that may contain non-serializable types
        return {"id": "evt-bad", "data": coro}

    event = SimpleNamespace()
    event.model_dump = MagicMock(side_effect=model_dump_side_effect)

    result = _serialize_event_safe(event)

    assert result["id"] == "evt-bad"  # nosec
    assert isinstance(result["data"], str)  # nosec — coroutine was sanitized
    assert "coroutine" in result["data"]  # nosec


# ---------------------------------------------------------------------------
# append_event: serialization is pre-computed before any DB operation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_append_event_aborts_before_db_if_serialization_fails() -> None:
    """When _serialize_event_safe raises, no DB operation is attempted.

    The partial-update hazard (session row updated but message row not inserted)
    is prevented by computing serialization before the first DB call.
    """
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True
    service.supabase_client = MagicMock()

    session = SimpleNamespace(
        id="session-fail",
        app_name="test_app",
        user_id="user@example.com",
        last_update_time=datetime(2025, 3, 9, 12, 0, 0, tzinfo=UTC).timestamp(),
    )
    event = SimpleNamespace(
        partial=False,
        timestamp=datetime(2025, 3, 9, 12, 1, 0, tzinfo=UTC).timestamp(),
        actions=None,
    )

    serialization_error = PydanticSerializationError(
        "Unable to serialize unknown type: <class 'coroutine'>"
    )

    with (
        patch.object(service, "_trim_temp_delta_state", return_value=event),
        patch(
            "src.session.supabase._serialize_event_safe",
            side_effect=serialization_error,
        ),
    ):
        with pytest.raises(PydanticSerializationError):
            await service.append_event(session, event)

    # The Supabase client table() should never have been called for updates
    service.supabase_client.table.assert_not_called()


@pytest.mark.asyncio
async def test_apply_append_event_state_delta_uses_global_app_user_email() -> None:
    """App-level state deltas must target the global row (user_email = '')."""
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True

    client = MagicMock(spec=["table"])
    app_select_builder = MagicMock()
    app_select_builder.eq = MagicMock(return_value=app_select_builder)
    app_select_builder.execute = MagicMock(
        return_value=MagicMock(data=[{"state": {"shared": "value"}}])
    )
    app_update_builder = MagicMock()
    app_update_builder.eq = MagicMock(return_value=app_update_builder)
    app_update_builder.execute = MagicMock(return_value=MagicMock())

    app_states_table = MagicMock()
    app_states_table.select = MagicMock(return_value=app_select_builder)
    app_states_table.update = MagicMock(return_value=app_update_builder)

    def table(name):
        if name == "storage_app_states":
            return app_states_table
        return MagicMock()

    client.table = MagicMock(side_effect=table)
    service.supabase_client = client

    session = SimpleNamespace(app_name="test_app", user_id="user@example.com")
    storage_session = {"state": {}}
    event = SimpleNamespace(
        actions=SimpleNamespace(state_delta={"app:flag": True}),
    )
    with patch(
        "src.session.supabase._session_util.extract_state_delta",
        return_value={"app": {"flag": True}, "user": {}, "session": {}},
    ):
        service._apply_append_event_state_delta(session, storage_session, event)

    app_select_builder.eq.assert_any_call(
        "user_email", settings.STORAGE_GLOBAL_APP_USER_EMAIL
    )
    app_update_builder.eq.assert_any_call(
        "user_email", settings.STORAGE_GLOBAL_APP_USER_EMAIL
    )
    app_update_builder.execute.assert_called_once()


@pytest.mark.asyncio
async def test_apply_append_event_state_delta_inserts_missing_global_app_row() -> None:
    """When the global app-state row is absent, append must insert it (composite PK)."""
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True

    client = MagicMock(spec=["table"])
    app_select_builder = MagicMock()
    app_select_builder.eq = MagicMock(return_value=app_select_builder)
    app_select_builder.execute = MagicMock(return_value=MagicMock(data=[]))

    app_insert_builder = MagicMock()
    app_insert_builder.execute = MagicMock(return_value=MagicMock())

    app_states_table = MagicMock()
    app_states_table.select = MagicMock(return_value=app_select_builder)
    app_states_table.insert = MagicMock(return_value=app_insert_builder)

    def table(name):
        if name == "storage_app_states":
            return app_states_table
        return MagicMock()

    client.table = MagicMock(side_effect=table)
    service.supabase_client = client

    session = SimpleNamespace(app_name="test_app", user_id="user@example.com")
    storage_session = {"state": {}}
    event = SimpleNamespace(
        actions=SimpleNamespace(state_delta={"app:flag": True}),
    )
    with patch(
        "src.session.supabase._session_util.extract_state_delta",
        return_value={"app": {"flag": True}, "user": {}, "session": {}},
    ):
        service._apply_append_event_state_delta(session, storage_session, event)

    app_states_table.insert.assert_called_once_with(
        {
            "app_name": "test_app",
            "user_email": settings.STORAGE_GLOBAL_APP_USER_EMAIL,
            "state": {"flag": True},
        }
    )


@pytest.mark.asyncio
async def test_append_event_stores_sanitized_payload_when_event_contains_coroutine(
    mock_supabase_client,
    session_with_stale_time,
) -> None:
    """When model_dump(mode='json') fails, the fallback stores a sanitized message.

    Verifies end-to-end that a coroutine inside the event data is replaced with
    a sentinel string and the message row is still written (no data is silently
    dropped).
    """

    async def _leaked_coro() -> None:
        pass

    coro = _leaked_coro()

    def model_dump_side_effect(*args, **kwargs):
        if kwargs.get("mode") == "json":
            raise PydanticSerializationError(
                "Unable to serialize unknown type: <class 'coroutine'>"
            )
        return {"id": "evt-coro", "result": coro}

    event = SimpleNamespace(
        partial=False,
        timestamp=datetime(2025, 3, 9, 12, 2, 0, tzinfo=UTC).timestamp(),
        actions=None,
        model_dump=MagicMock(side_effect=model_dump_side_effect),
    )

    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service.supabase_client = mock_supabase_client
    service._tables_prepared = True

    with (
        patch.object(service, "_trim_temp_delta_state", return_value=event),
        patch(
            "src.session.supabase.BaseSessionService.append_event",
            new_callable=AsyncMock,
            return_value=event,
        ),
    ):
        result = await service.append_event(session_with_stale_time, event)

    assert result is event  # nosec

    # Verify the insert was called with a sanitized (non-coroutine) payload
    messages_table = mock_supabase_client.table("storage_messages")
    insert_call_args = messages_table.insert.call_args
    assert insert_call_args is not None  # nosec
    insert_payload = insert_call_args[0][0]
    uuid.UUID(insert_payload["id"])  # nosec — row id must be a valid UUID
    stored_message_data = insert_payload["message_data"]
    assert stored_message_data["id"] == "evt-coro"  # nosec
    stored_result = stored_message_data["result"]
    assert isinstance(stored_result, str)  # nosec — was sanitized
    assert "coroutine" in stored_result  # nosec


@pytest.mark.asyncio
async def test_append_event_insert_includes_uuid_id(
    mock_supabase_client,
    session_with_stale_time,
    minimal_event,
) -> None:
    """Every storage_messages insert must include a valid UUID primary key."""
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service.supabase_client = mock_supabase_client
    service._tables_prepared = True

    with (
        patch.object(
            service,
            "_trim_temp_delta_state",
            return_value=minimal_event,
        ),
        patch(
            "src.session.supabase.BaseSessionService.append_event",
            new_callable=AsyncMock,
            return_value=minimal_event,
        ),
    ):
        await service.append_event(session_with_stale_time, minimal_event)

    messages_table = mock_supabase_client.table("storage_messages")
    insert_call_args = messages_table.insert.call_args
    assert insert_call_args is not None  # nosec
    insert_payload = insert_call_args[0][0]
    assert "id" in insert_payload  # nosec
    parsed = uuid.UUID(insert_payload["id"])
    assert str(parsed) == insert_payload["id"]  # nosec


# ---------------------------------------------------------------------------
# Strict update_time advance + unique-key retry
# ---------------------------------------------------------------------------


def test_next_update_time_iso_uses_event_when_newer() -> None:
    db = datetime(2025, 3, 9, 12, 1, 0, tzinfo=UTC).isoformat()
    event = datetime(2025, 3, 9, 12, 2, 0, tzinfo=UTC).isoformat()
    assert _next_update_time_iso(db, event) == event  # nosec


def test_next_update_time_iso_bumps_when_event_equal_or_older() -> None:
    db_dt = datetime(2025, 3, 9, 12, 1, 0, 956722, tzinfo=UTC)
    db = db_dt.isoformat()
    equal = db_dt.isoformat()
    older = (db_dt - timedelta(seconds=2)).isoformat()
    expected = (db_dt + timedelta(microseconds=1)).isoformat()
    assert _next_update_time_iso(db, equal) == expected  # nosec
    assert _next_update_time_iso(db, older) == expected  # nosec


@pytest.mark.asyncio
async def test_append_event_advances_when_event_timestamp_not_newer() -> None:
    """Equal/older event time must not reuse DB update_time as the message key."""
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True

    db_update_time = datetime(2025, 3, 9, 12, 1, 0, 956722, tzinfo=UTC)
    event_time = datetime(2025, 3, 9, 12, 0, 58, tzinfo=UTC)  # older than DB
    advanced = db_update_time + timedelta(microseconds=1)

    storage_session = {
        "app_name": "test_app",
        "user_email": "user@example.com",
        "id": "session-equal-ts",
        "name": None,
        "state": {},
        "update_time": db_update_time.isoformat(),
    }
    session_res = MagicMock()
    session_res.data = [storage_session]

    updated_row = {
        **storage_session,
        "update_time": advanced.isoformat(),
    }
    update_res = MagicMock()
    update_res.data = [updated_row]
    update_res.count = 1

    select_builder = MagicMock()
    select_builder.eq = MagicMock(return_value=select_builder)
    select_builder.execute = MagicMock(return_value=session_res)

    update_builder = MagicMock()
    update_builder.eq = MagicMock(return_value=update_builder)
    update_builder.execute = MagicMock(return_value=update_res)

    sessions_table = MagicMock()
    sessions_table.select = MagicMock(return_value=select_builder)
    sessions_table.update = MagicMock(return_value=update_builder)

    insert_builder = MagicMock()
    insert_builder.execute = MagicMock(return_value=None)
    messages_table = MagicMock()
    messages_table.insert = MagicMock(return_value=insert_builder)

    client = MagicMock(spec=["table"])

    def table(name):
        if name == "storage_sessions":
            return sessions_table
        if name == "storage_messages":
            return messages_table
        return MagicMock()

    client.table = MagicMock(side_effect=table)
    service.supabase_client = client

    session = SimpleNamespace(
        id="session-equal-ts",
        app_name="test_app",
        user_id="user@example.com",
        last_update_time=db_update_time.timestamp(),
    )
    event = SimpleNamespace(
        partial=False,
        timestamp=event_time.timestamp(),
        actions=None,
        model_dump=MagicMock(
            return_value={"id": "evt-old", "timestamp": event_time.timestamp()}
        ),
    )

    with (
        patch.object(service, "_trim_temp_delta_state", return_value=event),
        patch(
            "src.session.supabase.BaseSessionService.append_event",
            new_callable=AsyncMock,
            return_value=event,
        ),
    ):
        await service.append_event(session, event)

    sessions_table.update.assert_called_once_with(
        {"update_time": advanced.isoformat()},
        count="exact",
    )
    insert_payload = messages_table.insert.call_args[0][0]
    assert insert_payload["timestamp"] == advanced.isoformat()  # nosec
    assert insert_payload["timestamp"] != db_update_time.isoformat()  # nosec


@pytest.mark.asyncio
async def test_append_event_retries_with_bumped_timestamp_on_23505() -> None:
    """Duplicate-key insert retries with a strictly advanced timestamp, not the same key."""
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True

    db_t0 = datetime(2025, 3, 9, 12, 1, 0, tzinfo=UTC)
    event_time = datetime(2025, 3, 9, 12, 2, 0, tzinfo=UTC)
    # After first CAS succeeds at event_time; second attempt advances +1µs
    bumped = event_time + timedelta(microseconds=1)

    storage_session_t0 = {
        "app_name": "test_app",
        "user_email": "user@example.com",
        "id": "session-dup",
        "name": None,
        "state": {},
        "update_time": db_t0.isoformat(),
    }
    storage_session_t1 = {
        **storage_session_t0,
        "update_time": event_time.isoformat(),
    }

    session_res_t0 = MagicMock()
    session_res_t0.data = [storage_session_t0]
    session_res_t1 = MagicMock()
    session_res_t1.data = [storage_session_t1]

    update_res_t1 = MagicMock()
    update_res_t1.data = [{**storage_session_t0, "update_time": event_time.isoformat()}]
    update_res_t1.count = 1
    update_res_t2 = MagicMock()
    update_res_t2.data = [{**storage_session_t1, "update_time": bumped.isoformat()}]
    update_res_t2.count = 1

    select_builder = MagicMock()
    select_builder.eq = MagicMock(return_value=select_builder)
    select_builder.execute = MagicMock(side_effect=[session_res_t0, session_res_t1])

    update_builder = MagicMock()
    update_builder.eq = MagicMock(return_value=update_builder)
    update_builder.execute = MagicMock(side_effect=[update_res_t1, update_res_t2])

    sessions_table = MagicMock()
    sessions_table.select = MagicMock(return_value=select_builder)
    sessions_table.update = MagicMock(return_value=update_builder)

    dup_error = PostgRESTAPIError(
        {
            "message": 'duplicate key value violates unique constraint "idx_storage_messages_session_event"',
            "code": "23505",
            "hint": None,
            "details": "Key (app_name, user_email, session_id, timestamp)=(...)",
        }
    )
    insert_builder = MagicMock()
    insert_builder.execute = MagicMock(side_effect=[dup_error, None])
    messages_table = MagicMock()
    messages_table.insert = MagicMock(return_value=insert_builder)

    client = MagicMock(spec=["table"])

    def table(name):
        if name == "storage_sessions":
            return sessions_table
        if name == "storage_messages":
            return messages_table
        return MagicMock()

    client.table = MagicMock(side_effect=table)
    service.supabase_client = client

    session = SimpleNamespace(
        id="session-dup",
        app_name="test_app",
        user_id="user@example.com",
        last_update_time=db_t0.timestamp(),
    )
    event = SimpleNamespace(
        partial=False,
        timestamp=event_time.timestamp(),
        actions=None,
        model_dump=MagicMock(
            return_value={"id": "evt-dup", "timestamp": event_time.timestamp()}
        ),
    )

    with (
        patch.object(service, "_trim_temp_delta_state", return_value=event),
        patch(
            "src.session.supabase.BaseSessionService.append_event",
            new_callable=AsyncMock,
            return_value=event,
        ),
        patch("src.session.supabase.asyncio.sleep", new_callable=AsyncMock),
    ):
        result = await service.append_event(session, event)

    assert result is event  # nosec
    assert messages_table.insert.call_count == 2  # nosec
    first_ts = messages_table.insert.call_args_list[0][0][0]["timestamp"]
    second_ts = messages_table.insert.call_args_list[1][0][0]["timestamp"]
    assert first_ts == event_time.isoformat()  # nosec
    assert second_ts == bumped.isoformat()  # nosec
    assert second_ts != first_ts  # nosec
    assert sessions_table.update.call_count == 2  # nosec


@pytest.mark.asyncio
async def test_append_event_applies_temp_state_before_trim(
    mock_supabase_client,
) -> None:
    """ADK 2.8 requires temp: keys on the in-memory session, not in storage."""
    from google.adk.events.event import Event
    from google.adk.events.event_actions import EventActions

    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service.supabase_client = mock_supabase_client
    service._tables_prepared = True

    session = SimpleNamespace(
        id="session-123",
        app_name="test_app",
        user_id="user@example.com",
        last_update_time=datetime(2025, 3, 9, 12, 0, 0, tzinfo=UTC).timestamp(),
        state={},
        events=[],
    )
    event = Event(
        author="agent",
        invocation_id="inv-temp",
        actions=EventActions(state_delta={"temp:scratch": "keep-in-memory", "bar": 1}),
    )
    event.timestamp = datetime(2025, 3, 9, 12, 2, 0, tzinfo=UTC).timestamp()

    with patch(
        "src.session.supabase.BaseSessionService.append_event",
        new_callable=AsyncMock,
        return_value=event,
    ):
        result = await service.append_event(session, event)

    assert result is event  # nosec
    assert session.state["temp:scratch"] == "keep-in-memory"  # nosec
    assert "temp:scratch" not in (event.actions.state_delta or {})  # nosec
    assert event.actions.state_delta == {"bar": 1}  # nosec
    stored = mock_supabase_client.table("storage_messages").insert.call_args[0][0]
    stored_delta = (stored["message_data"].get("actions") or {}).get(
        "state_delta"
    ) or {}
    assert "temp:scratch" not in stored_delta  # nosec


@pytest.mark.asyncio
async def test_get_user_state_returns_raw_keys() -> None:
    """ADK 2.8 BaseSessionService.get_user_state must not raise NotImplementedError."""
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True

    select_builder = MagicMock()
    select_builder.eq = MagicMock(return_value=select_builder)
    select_builder.execute = MagicMock(
        return_value=SimpleNamespace(data=[{"state": {"locale": "en"}}])
    )
    table = MagicMock()
    table.select = MagicMock(return_value=select_builder)
    service.supabase_client = MagicMock()
    service.supabase_client.table = MagicMock(return_value=table)

    state = await service.get_user_state(app_name="app", user_id="user@example.com")
    assert state == {"locale": "en"}  # nosec


@pytest.mark.asyncio
async def test_get_user_state_empty_when_missing() -> None:
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True

    select_builder = MagicMock()
    select_builder.eq = MagicMock(return_value=select_builder)
    select_builder.execute = MagicMock(return_value=SimpleNamespace(data=[]))
    table = MagicMock()
    table.select = MagicMock(return_value=select_builder)
    service.supabase_client = MagicMock()
    service.supabase_client.table = MagicMock(return_value=table)

    state = await service.get_user_state(app_name="app", user_id="missing@example.com")
    assert state == {}  # nosec
