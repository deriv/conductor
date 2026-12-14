"""Tests for fast event pickup: immediate ack, dispatch-pool offload, dedupe.

Covers the slack-pickup-latency fix set:
- Listener wrappers ack the envelope before any slow I/O runs (Bolt only
  transmits the Socket Mode ack after the listener returns).
- The handler body is dispatched to a bounded pool, never blocking a Socket
  Mode worker thread.
- Slack re-deliveries (same envelope ``event_id``) are dropped before
  dispatch.
- The capped rate-limit retry handler never sleeps past
  SLACK_API_RATE_LIMIT_MAX_WAIT_SECONDS.
- Socket Mode concurrency / dispatch pool settings are wired.
"""

import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from slack_app.clients.slack_client import (
    CappedRateLimitRetryHandler,
    build_web_client,
)
from slack_app.deps import SlackDeps, set_deps
from slack_app.handlers.event_handler import SlackEventHandler
from slack_app.listeners.events.app_mention import handle_app_mention
from slack_app.listeners.events.message import handle_message
from slack_app.settings import settings

BOT_ID = "UBOT123"
CHANNEL = "CCHANNEL"
USER_ID = "UUSER"
EVENT_TS = "1111111111.000001"
EVENT_ID = "Ev0DUMMYEVENT"


@pytest.fixture
def handler():
    """SlackEventHandler with all external dependencies mocked."""
    return SlackEventHandler(
        message_service=MagicMock(),
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id=BOT_ID,
        authorization_timeout=5.0,
    )


@pytest.fixture(autouse=True)
def _deps(handler):
    """Point listener wrappers at the mocked handler."""
    deps = SlackDeps(
        handler=handler, adk_base_url="http://adk", http_client=MagicMock()
    )
    set_deps(deps)
    yield deps


def _mention_event() -> dict:
    return {
        "type": "app_mention",
        "user": USER_ID,
        "channel": CHANNEL,
        "ts": EVENT_TS,
        "text": f"<@{BOT_ID}> hello",
    }


def _body(event_id: str | None = EVENT_ID) -> dict:
    return {"event_id": event_id, "event": _mention_event()}


class TestListenerAcksBeforeDispatch:
    def test_app_mention_acks_and_dispatches(self, handler) -> None:
        ack = MagicMock()
        ran = threading.Event()
        with patch.object(
            handler, "handle_app_mention", side_effect=lambda *a, **k: ran.set()
        ) as mock_handle:
            handle_app_mention(
                _mention_event(),
                say=MagicMock(),
                ack=ack,
                body=_body(),
                context={"team_id": "T1"},
            )
        # ack happened synchronously on the listener thread.
        ack.assert_called_once()
        # The slow path ran on the dispatch pool, not the listener thread.
        assert ran.wait(timeout=5)
        mock_handle.assert_called_once()

    def test_message_acks_and_dispatches(self, handler) -> None:
        ack = MagicMock()
        ran = threading.Event()
        with patch.object(
            handler, "handle_message", side_effect=lambda *a, **k: ran.set()
        ) as mock_handle:
            handle_message(
                _mention_event(),
                say=MagicMock(),
                ack=ack,
                body=_body(),
                context={"team_id": "T1"},
            )
        ack.assert_called_once()
        assert ran.wait(timeout=5)
        mock_handle.assert_called_once()

    def test_dispatch_failure_is_swallowed(self, handler) -> None:
        # A failing handler task must not kill the pool: later tasks still run.
        def _boom() -> None:
            raise RuntimeError("boom")

        ran = threading.Event()
        handler.dispatch_async(_boom)
        handler.dispatch_async(ran.set)
        assert ran.wait(timeout=5)


class TestRetryDedupe:
    def test_duplicate_event_id_dropped(self, handler) -> None:
        ran = threading.Event()
        with patch.object(
            handler, "handle_app_mention", side_effect=lambda *a, **k: ran.set()
        ) as mock_handle:
            handle_app_mention(
                _mention_event(),
                say=MagicMock(),
                ack=MagicMock(),
                body=_body(),
                context={"team_id": "T1"},
            )
            assert ran.wait(timeout=5)
            mock_handle.reset_mock()
            # Slack re-delivers the same envelope after a late ack.
            handle_app_mention(
                _mention_event(),
                say=MagicMock(),
                ack=MagicMock(),
                body=_body(),
                context={"team_id": "T1"},
            )
        mock_handle.assert_not_called()

    def test_distinct_event_ids_both_dispatch(self, handler) -> None:
        calls = threading.Event()
        calls.count = 0  # type: ignore[attr-defined]

        def _count(*a, **k) -> None:
            calls.count += 1  # type: ignore[attr-defined]
            if calls.count == 2:  # type: ignore[attr-defined]
                calls.set()

        with patch.object(
            handler, "handle_app_mention", side_effect=_count
        ) as mock_handle:
            for event_id in ("Ev0ONE", "Ev0TWO"):
                handle_app_mention(
                    _mention_event(),
                    say=MagicMock(),
                    ack=MagicMock(),
                    body=_body(event_id),
                    context={"team_id": "T1"},
                )
            assert calls.wait(timeout=5)
        assert mock_handle.call_count == 2

    def test_event_dedupe_key_prefers_envelope_id(self) -> None:
        assert SlackEventHandler.event_dedupe_key(_body(), _mention_event()) == EVENT_ID

    def test_event_dedupe_key_falls_back_to_channel_ts(self) -> None:
        event = _mention_event()
        assert (
            SlackEventHandler.event_dedupe_key(None, event) == f"{CHANNEL}:{EVENT_TS}"
        )

    def test_mark_event_seen_expires(self, handler) -> None:
        with patch.object(settings, "SLACK_EVENT_DEDUPE_TTL_SECONDS", 0.05):
            assert handler.mark_event_seen("key-1") is True
            assert handler.mark_event_seen("key-1") is False
            time.sleep(0.06)
            assert handler.mark_event_seen("key-1") is True

    def test_mark_event_seen_none_key_always_new(self, handler) -> None:
        assert handler.mark_event_seen(None) is True
        assert handler.mark_event_seen("") is True


class TestCappedRateLimitRetryHandler:
    def _make_response(self, retry_after: str) -> MagicMock:
        response = MagicMock()
        response.headers = {"Retry-After": [retry_after]}
        return response

    def test_sleep_capped_at_setting(self) -> None:
        sleeps: list[float] = []
        state = MagicMock()
        handler = CappedRateLimitRetryHandler(max_retry_count=1)
        with patch("slack_app.clients.slack_client.time.sleep", sleeps.append):
            handler.prepare_for_next_attempt(
                state=state,
                request=MagicMock(url="https://slack.com/api/chat.postMessage"),
                response=self._make_response("60"),
                error=None,
            )
        assert len(sleeps) == 1
        # Full jitter adds < 1s; the cap must still hold.
        assert sleeps[0] <= settings.SLACK_API_RATE_LIMIT_MAX_WAIT_SECONDS + 1.0
        state.increment_current_attempt.assert_called_once()

    def test_short_retry_after_not_extended(self) -> None:
        sleeps: list[float] = []
        state = MagicMock()
        handler = CappedRateLimitRetryHandler(max_retry_count=1)
        with patch("slack_app.clients.slack_client.time.sleep", sleeps.append):
            handler.prepare_for_next_attempt(
                state=state,
                request=MagicMock(),
                response=self._make_response("1"),
                error=None,
            )
        assert len(sleeps) == 1
        assert sleeps[0] < 3.0

    def test_build_web_client_uses_capped_handler(self) -> None:
        client = build_web_client("xoxb-test")
        assert any(
            isinstance(h, CappedRateLimitRetryHandler) for h in client.retry_handlers
        )


class TestPoolConfiguration:
    def test_dispatch_pool_sized_from_settings(self, handler) -> None:
        assert handler._dispatch_pool._max_workers == max(  # noqa: SLF001
            2, settings.SLACK_DISPATCH_MAX_WORKERS
        )

    def test_release_for_deploy_stops_dispatch_pool(self, handler) -> None:
        handler._in_flight = MagicMock()
        handler.release_for_deploy()
        assert handler._dispatch_pool._shutdown  # noqa: SLF001
