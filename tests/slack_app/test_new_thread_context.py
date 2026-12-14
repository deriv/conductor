"""Tests for the deterministic-trigger agentic thread-context lookup.

Covers the fix for the intermittent "bot doesn't read the whole thread" issue:
when a human starts a thread and @mentions the bot in a later reply, the ADK
session starts empty, so earlier thread messages (e.g. a PR link in the
parent) are invisible to the agent.  Relying on the system-prompt instruction
to call ``fetch_slack_thread`` was intermittent — the model could not tell
that earlier context existed, so it never decided to look.

The fix appends a turn-level system note (``_THREAD_CONTEXT_LOOKUP_NOTE``) to
the first bot turn inside such a thread, ordering the tool call as the
agent's FIRST action.  Later turns in the same thread are unaffected because
their history lives in the ADK session.

- The note is appended on the first in-thread turn (and only then).
- No note for top-level mentions or thread-root messages.
- No note once the thread has been served (in-memory registry).
- handle_app_mention forwards ``is_thread`` to _process_query_async.
"""

from unittest.mock import MagicMock, patch

import pytest

from slack_app.handlers.event_handler import (
    _THREAD_CONTEXT_LOOKUP_NOTE,
    _THREADS_SEEN_MAX_SIZE,
    SlackEventHandler,
)

BOT_ID = "UBOTCTX1"
CHANNEL = "CCTXCHAN1"
THREAD_TS = "1700000000.000001"
TRIGGER_TS = "1700000000.000099"
USER_ID = "UCTXUSER1"


@pytest.fixture
def handler(allow_all_authorization):
    """SlackEventHandler with all external dependencies mocked."""
    h = SlackEventHandler(
        message_service=MagicMock(),
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id=BOT_ID,
        authorization_timeout=5.0,
    )
    allow_all_authorization(h)
    return h


class TestThreadSeenRegistry:
    """Bounded in-memory registry of threads the bot has already served."""

    def test_unseen_thread_reports_not_seen(self, handler) -> None:
        assert handler._thread_seen_before(THREAD_TS) is False

    def test_marked_thread_reports_seen(self, handler) -> None:
        handler._mark_thread_seen(THREAD_TS)
        assert handler._thread_seen_before(THREAD_TS) is True

    def test_registry_flushes_when_full(self, handler) -> None:
        for i in range(_THREADS_SEEN_MAX_SIZE):
            handler._mark_thread_seen(f"1700000001.{i:06d}")
        assert len(handler._threads_seen) == _THREADS_SEEN_MAX_SIZE

        handler._mark_thread_seen("1700000002.000000")

        # Fail-open: after a flush, old entries are forgotten (one redundant
        # lookup note at most) and the registry stays bounded.
        assert len(handler._threads_seen) == 1
        assert handler._thread_seen_before("1700000002.000000") is True


class TestMentionForwardsIsThread:
    """handle_app_mention must forward is_thread to _process_query_async."""

    def _capture(self, handler: SlackEventHandler, event: dict) -> dict:
        captured: dict = {}

        def fake_process(user_query, *args, **kwargs) -> None:
            captured["args"] = args
            captured["kwargs"] = kwargs

        with (
            patch.object(handler, "_process_query_async", side_effect=fake_process),
            patch.object(
                handler._worker_pool,
                "submit",
                side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs),
            ),
        ):
            handler.handle_app_mention(event, say=MagicMock(), ack=MagicMock())
        return captured

    def test_thread_reply_mention_sets_is_thread(self, handler) -> None:
        event = {
            "user": USER_ID,
            "channel": CHANNEL,
            "ts": TRIGGER_TS,
            "thread_ts": THREAD_TS,
            "text": f"<@{BOT_ID}> please review this PR",
        }

        captured = self._capture(handler, event)

        assert captured["kwargs"].get("is_thread") is True

    def test_top_level_mention_clears_is_thread(self, handler) -> None:
        event = {
            "user": USER_ID,
            "channel": CHANNEL,
            "ts": THREAD_TS,
            "text": f"<@{BOT_ID}> hello",
        }

        captured = self._capture(handler, event)

        assert captured["kwargs"].get("is_thread") is False


class TestProcessQueryAsyncLookupNote:
    """End-to-end: the query sent to the ADK server carries the lookup note."""

    def _run(
        self,
        handler: SlackEventHandler,
        *,
        is_thread: bool = True,
        message_ts: str = TRIGGER_TS,
    ) -> str:
        """Run _process_query_async for an in-thread mention; return final_query."""
        handler.message_service.client.conversations_info.return_value = {
            "ok": True,
            "channel": {"name": "ctx-test-channel"},
        }
        handler.adk_client.run_agent_stream.return_value = iter([])

        handler._process_query_async(
            "please review this PR",
            THREAD_TS,
            CHANNEL,
            USER_ID,
            message_ts=message_ts,
            is_thread=is_thread,
        )

        assert handler.adk_client.run_agent_stream.called
        return handler.adk_client.run_agent_stream.call_args[0][0]

    def test_first_turn_in_thread_gets_lookup_note(self, handler) -> None:
        final_query = self._run(handler)

        assert _THREAD_CONTEXT_LOOKUP_NOTE in final_query
        assert "fetch_slack_thread" in final_query
        # The current request remains present and author-tagged.
        assert "please review this PR" in final_query
        assert "[Slack message from" in final_query
        # The tag carries the IDs the note tells the agent to use.
        assert f"channel_id={CHANNEL}" in final_query
        assert f"thread_id={THREAD_TS}" in final_query

    def test_no_note_once_thread_is_seen(self, handler) -> None:
        handler._mark_thread_seen(THREAD_TS)

        final_query = self._run(handler)

        assert _THREAD_CONTEXT_LOOKUP_NOTE not in final_query

    def test_no_note_for_non_thread_message(self, handler) -> None:
        final_query = self._run(handler, is_thread=False, message_ts=THREAD_TS)

        assert _THREAD_CONTEXT_LOOKUP_NOTE not in final_query

    def test_no_note_when_mention_is_thread_root(self, handler) -> None:
        """A mention that starts the thread has no earlier context to fetch."""
        final_query = self._run(handler, is_thread=True, message_ts=THREAD_TS)

        assert _THREAD_CONTEXT_LOOKUP_NOTE not in final_query

    def test_no_slack_api_call_for_context(self, handler) -> None:
        """The lookup is agentic — the handler itself never fetches the thread."""
        self._run(handler)

        handler.message_service.client.conversations_replies.assert_not_called()
