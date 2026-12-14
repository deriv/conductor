"""Tests for PatchedSqliteSessionService stale-session refresh."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from google.adk.events.event import Event
from google.adk.sessions.sqlite_session_service import SqliteSessionService

from src.session.patched_sqlite import PatchedSqliteSessionService


@pytest.mark.asyncio
async def test_creates_missing_parent_directory(tmp_path) -> None:
    db_path = tmp_path / "nested" / "session.db"
    service = PatchedSqliteSessionService(db_path=str(db_path))
    session = await service.create_session(
        app_name="discovery_agent",
        user_id="user",
        session_id="sess-dir",
    )
    assert session is not None
    assert db_path.is_file()


@pytest.mark.asyncio
async def test_append_event_refreshes_stale_last_update_time(
    tmp_path,
) -> None:
    db_path = tmp_path / "session.db"
    service = PatchedSqliteSessionService(db_path=str(db_path))

    session = await service.create_session(
        app_name="discovery_agent",
        user_id="user",
        session_id="sess-1",
    )

    # Advance DB via a successful append.
    first = Event(author="user", invocation_id="inv-1")
    first.timestamp = session.last_update_time + 1.0
    await service.append_event(session, first)
    assert session.last_update_time == first.timestamp

    # Simulate a stale in-memory session (another writer advanced the DB).
    stale = await service.get_session(
        app_name="discovery_agent",
        user_id="user",
        session_id="sess-1",
    )
    assert stale is not None
    stale.last_update_time = first.timestamp - 0.5

    second = Event(author="model", invocation_id="inv-1")
    second.timestamp = first.timestamp + 1.0

    # Must not raise — patch refreshes and retries.
    await service.append_event(stale, second)
    assert stale.last_update_time == second.timestamp


@pytest.mark.asyncio
async def test_append_event_rethrows_non_stale_value_error(tmp_path) -> None:
    service = PatchedSqliteSessionService(db_path=str(tmp_path / "s.db"))
    session = MagicMock()
    session.app_name = "a"
    session.user_id = "u"
    session.id = "id"
    session.last_update_time = 1.0
    event = Event(author="user", invocation_id="inv")

    async def boom(self, sess, ev):  # noqa: ANN001
        raise ValueError("not a session conflict")

    original = SqliteSessionService.append_event
    SqliteSessionService.append_event = boom  # type: ignore[method-assign]
    try:
        with pytest.raises(ValueError, match="not a session conflict"):
            await service.append_event(session, event)
    finally:
        SqliteSessionService.append_event = original  # type: ignore[method-assign]


@pytest.mark.asyncio
async def test_append_event_retries_until_success(tmp_path) -> None:
    service = PatchedSqliteSessionService(db_path=str(tmp_path / "retry.db"))
    session = MagicMock()
    session.app_name = "a"
    session.user_id = "u"
    session.id = "id"
    session.last_update_time = 1.0

    fresh = MagicMock()
    fresh.last_update_time = 2.0
    service.get_session = AsyncMock(return_value=fresh)

    event = Event(author="user", invocation_id="inv")
    event.timestamp = 3.0
    calls = {"n": 0}
    original = SqliteSessionService.append_event

    async def flaky(self, sess, ev):  # noqa: ANN001
        calls["n"] += 1
        if calls["n"] < 3:
            raise ValueError(
                "The last_update_time provided in the session object is "
                "earlier than the update_time in storage. "
                "Please check if it is a stale session."
            )
        sess.last_update_time = ev.timestamp
        return ev

    SqliteSessionService.append_event = flaky  # type: ignore[method-assign]
    try:
        result = await service.append_event(session, event)
    finally:
        SqliteSessionService.append_event = original  # type: ignore[method-assign]

    assert result is event
    assert calls["n"] == 3
    assert session.last_update_time == 3.0
    assert service.get_session.await_count == 2
