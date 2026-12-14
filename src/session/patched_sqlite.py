"""Patched SQLite session service with resilient stale-session handling.

The upstream SqliteSessionService raises a ValueError when the in-memory
session's last_update_time is older than the DB's update_time. This is the
correct behaviour for detecting true conflicts, but it also fires in a
benign, expected scenario:

    1. ag_ui_adk's _run_adk_in_background loads a session (T1).
    2. update_session_state appends a state-sync event; the DB update_time
       advances to T2 (= event.timestamp > T1).
    3. The ADK Runner then tries to append the user message with the session
       object from step 1 (still carrying T1) → stale check fails.

Parallel tool completions (common under ``adk web``) hit the same race:
one append advances DB update_time while another in-flight append still
holds the older in-memory timestamp.

This subclass catches that error, refreshes the in-memory timestamp from the
DB, and retries — turning a hard failure into a logged warning.
"""

from __future__ import annotations

from pathlib import Path

from google.adk.events.event import Event
from google.adk.sessions import Session
from google.adk.sessions.sqlite_session_service import SqliteSessionService

from src.logging import get_logger

logger = get_logger(__name__)

_STALE_SESSION_MARKER = "stale session"
_MAX_STALE_RETRIES = 5


class PatchedSqliteSessionService(SqliteSessionService):
    """SqliteSessionService with optimistic stale-session refresh.

    When append_event detects that the DB's update_time is ahead of the
    in-memory session's last_update_time (stale check), instead of raising
    it refreshes last_update_time from the DB and retries.
    """

    def __init__(self, db_path: str) -> None:
        parent = Path(db_path).expanduser().parent
        if str(parent) not in ("", "."):
            parent.mkdir(parents=True, exist_ok=True)
        super().__init__(db_path=db_path)

    async def append_event(self, session: Session, event: Event) -> Event:
        last_error: ValueError | None = None
        for attempt in range(_MAX_STALE_RETRIES):
            try:
                return await super().append_event(session, event)
            except ValueError as exc:
                if _STALE_SESSION_MARKER not in str(exc).lower():
                    raise
                last_error = exc

                fresh = await self.get_session(
                    app_name=session.app_name,
                    user_id=session.user_id,
                    session_id=session.id,
                )
                if fresh is None:
                    raise

                logger.warning(
                    "append_event: Session %s in-memory last_update_time was behind "
                    "DB update_time — refreshing in-memory timestamp and retrying "
                    "(attempt %d/%d).",
                    session.id,
                    attempt + 1,
                    _MAX_STALE_RETRIES,
                )
                # Take the max so a concurrent writer cannot move us backwards.
                session.last_update_time = max(
                    session.last_update_time, fresh.last_update_time
                )

        if last_error is None:
            raise RuntimeError(
                f"append_event: exhausted {_MAX_STALE_RETRIES} retries without an error"
            )
        raise last_error
