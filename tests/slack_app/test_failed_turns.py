"""Failed-turn stash and replay for turns that never reached the ADK server."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import httpx
import pytest

from slack_app.failed_turns import InMemoryFailedTurnStore
from slack_app.handlers.event_handler import SlackEventHandler
from slack_app.in_flight import InMemoryInFlightStore


@pytest.fixture
def failed_store() -> InMemoryFailedTurnStore:
    return InMemoryFailedTurnStore()


@pytest.fixture
def handler(failed_store: InMemoryFailedTurnStore) -> SlackEventHandler:
    return SlackEventHandler(
        message_service=MagicMock(),
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id="UBOT",
        authorization_timeout=5.0,
        in_flight_store=InMemoryInFlightStore(),
        failed_turn_store=failed_store,
    )


def _prime_adk_mocks(handler: SlackEventHandler) -> None:
    handler.adk_client.hold_stream_slot = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__enter__ = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__exit__ = MagicMock(
        return_value=False
    )
    handler.adk_client.ensure_session = MagicMock()
    handler.message_service.create_streaming_session.return_value = MagicMock(
        reply_ts=None
    )


def _raise(exc: BaseException):
    def _gen(*_a, **_k):
        raise exc
        yield  # pragma: no cover

    return _gen


class TestInMemoryFailedTurnStore:
    def test_add_pop_round_trip(self) -> None:
        store = InMemoryFailedTurnStore()
        store.add("111.1", "C1", "first question", "ConnectError")
        store.add("111.1", "C1", "second question", "ConnectTimeout")
        assert store.pop("111.1", max_age_seconds=3600) == [
            "first question",
            "second question",
        ]
        # Pop clears the row.
        assert store.pop("111.1", max_age_seconds=3600) == []

    def test_pop_missing_thread_returns_empty(self) -> None:
        assert InMemoryFailedTurnStore().pop("nope", max_age_seconds=3600) == []

    def test_pop_drops_stale_rows(self) -> None:
        store = InMemoryFailedTurnStore()
        store.add("111.1", "C1", "old question", "ConnectError")
        store.rows["111.1"].updated_at = (
            datetime.now(UTC) - timedelta(hours=2)
        ).isoformat()
        assert store.pop("111.1", max_age_seconds=3600) == []
        assert "111.1" not in store.rows

    def test_pop_keeps_rows_when_ttl_disabled(self) -> None:
        store = InMemoryFailedTurnStore()
        store.add("111.1", "C1", "question", "ConnectError")
        store.rows["111.1"].updated_at = (
            datetime.now(UTC) - timedelta(days=30)
        ).isoformat()
        assert store.pop("111.1", max_age_seconds=0) == ["question"]


class TestStashOnTransportFailure:
    def test_connect_error_stashes_tagged_query(
        self, handler: SlackEventHandler, failed_store: InMemoryFailedTurnStore
    ) -> None:
        _prime_adk_mocks(handler)
        handler.adk_client.ensure_session.side_effect = httpx.ConnectError("cut")

        handler._process_query_async(
            "create spec PR from issue 1428", "111.1", "C1", "U1", "T1"
        )

        stashed = failed_store.rows.get("111.1")
        assert stashed is not None
        assert len(stashed.queries) == 1
        assert "create spec PR from issue 1428" in stashed.queries[0]
        # The trusted author tag is preserved so replay keeps attribution.
        assert "[Slack message from U1" in stashed.queries[0]
        assert stashed.error_type == "ConnectError"
        # The user still gets the connection-error message.
        text = handler.message_service.send_message.call_args.kwargs["text"]
        assert "couldn't connect to my brain" in text

    def test_connect_error_mid_stream_stashes(
        self, handler: SlackEventHandler, failed_store: InMemoryFailedTurnStore
    ) -> None:
        _prime_adk_mocks(handler)
        handler.adk_client.run_agent_stream = _raise(httpx.ConnectError("cut"))

        handler._process_query_async("hello", "111.1", "C1", "U1", "T1")

        assert failed_store.rows["111.1"].queries

    def test_pool_timeout_stashes(
        self, handler: SlackEventHandler, failed_store: InMemoryFailedTurnStore
    ) -> None:
        _prime_adk_mocks(handler)
        handler.adk_client.run_agent_stream = _raise(httpx.PoolTimeout("full"))

        handler._process_query_async("hello", "111.1", "C1", "U1", "T1")

        assert failed_store.rows["111.1"].queries

    def test_remote_protocol_error_does_not_stash(
        self, handler: SlackEventHandler, failed_store: InMemoryFailedTurnStore
    ) -> None:
        """The request may have been delivered — replaying would duplicate."""
        _prime_adk_mocks(handler)
        handler.adk_client.run_agent_stream = _raise(
            httpx.RemoteProtocolError("disconnected")
        )

        handler._process_query_async("hello", "111.1", "C1", "U1", "T1")

        assert "111.1" not in failed_store.rows

    def test_http_status_error_does_not_stash(
        self, handler: SlackEventHandler, failed_store: InMemoryFailedTurnStore
    ) -> None:
        """The server saw the request and may have appended the message."""
        _prime_adk_mocks(handler)
        request = httpx.Request("POST", "http://adk/run_sse")
        handler.adk_client.run_agent_stream = _raise(
            httpx.HTTPStatusError(
                "unavailable",
                request=request,
                response=httpx.Response(503, request=request),
            )
        )

        handler._process_query_async("hello", "111.1", "C1", "U1", "T1")

        assert "111.1" not in failed_store.rows

    def test_resume_turn_is_never_stashed(
        self, handler: SlackEventHandler, failed_store: InMemoryFailedTurnStore
    ) -> None:
        from slack_app.in_flight import InFlightTurn

        _prime_adk_mocks(handler)
        handler.adk_client.run_agent_stream = _raise(httpx.ConnectError("cut"))

        handler._process_query_async(
            "",
            "111.1",
            "C1",
            "U1",
            "T1",
            resume_turn=InFlightTurn(
                thread_ts="111.1",
                channel_id="C1",
                session_id="111.1",
                user_id="thread-C1",
            ),
        )

        assert "111.1" not in failed_store.rows


class TestReplayOnNextMessage:
    def test_next_turn_prepends_stashed_queries(
        self, handler: SlackEventHandler, failed_store: InMemoryFailedTurnStore
    ) -> None:
        failed_store.add(
            "111.1", "C1", "[Slack message from U1]\nlost query", "ConnectError"
        )
        _prime_adk_mocks(handler)
        handler.adk_client.run_agent_stream = MagicMock(return_value=iter([]))

        handler._process_query_async("retry", "111.1", "C1", "U1", "T1")

        sent = handler.adk_client.run_agent_stream.call_args.args[0]
        assert "REPLAYED_FAILED_TURN_START" in sent
        assert "lost query" in sent
        assert "REPLAYED_FAILED_TURN_END" in sent
        # The new message follows the replayed turn.
        assert sent.index("lost query") < sent.index("retry")
        # The stash was consumed.
        assert "111.1" not in failed_store.rows

    def test_no_stash_means_plain_query(self, handler: SlackEventHandler) -> None:
        _prime_adk_mocks(handler)
        handler.adk_client.run_agent_stream = MagicMock(return_value=iter([]))

        handler._process_query_async("hello", "111.1", "C1", "U1", "T1")

        sent = handler.adk_client.run_agent_stream.call_args.args[0]
        assert "REPLAYED_FAILED_TURN_START" not in sent

    def test_full_failure_then_retry_cycle(
        self, handler: SlackEventHandler, failed_store: InMemoryFailedTurnStore
    ) -> None:
        """End-to-end: ConnectError loses the turn, the next message replays it."""
        _prime_adk_mocks(handler)
        handler.adk_client.ensure_session.side_effect = httpx.ConnectError("cut")
        handler._process_query_async(
            "create spec PR from issue 1428", "111.1", "C1", "U1", "T1"
        )

        handler.adk_client.ensure_session.side_effect = None
        handler.adk_client.run_agent_stream = MagicMock(return_value=iter([]))
        handler._process_query_async("retry", "111.1", "C1", "U1", "T1")

        sent = handler.adk_client.run_agent_stream.call_args.args[0]
        assert "create spec PR from issue 1428" in sent
        assert "REPLAYED_FAILED_TURN_START" in sent
        assert "111.1" not in failed_store.rows

    def test_replay_disabled_by_setting(
        self, handler: SlackEventHandler, failed_store: InMemoryFailedTurnStore
    ) -> None:
        from slack_app.handlers import event_handler as eh

        original = eh.settings.SLACK_FAILED_TURN_REPLAY_ENABLED
        eh.settings.SLACK_FAILED_TURN_REPLAY_ENABLED = False
        try:
            _prime_adk_mocks(handler)
            handler.adk_client.run_agent_stream = _raise(httpx.ConnectError("cut"))
            handler._process_query_async("hello", "111.1", "C1", "U1", "T1")
            assert "111.1" not in failed_store.rows
        finally:
            eh.settings.SLACK_FAILED_TURN_REPLAY_ENABLED = original
