"""Handler persist / overlap / adopt / shutdown for Slack in-flight resume."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import httpx
import pytest

from slack_app.handlers.event_handler import (
    NormalizedRequest,
    SlackEventHandler,
    SurfaceType,
)
from slack_app.in_flight import InFlightTurn, InMemoryInFlightStore
from slack_app.services.message_service import SlackStreamingSession
from src.config.settings import settings


@pytest.fixture
def store() -> InMemoryInFlightStore:
    return InMemoryInFlightStore()


@pytest.fixture
def handler(store: InMemoryInFlightStore) -> SlackEventHandler:
    return SlackEventHandler(
        message_service=MagicMock(),
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id="UBOT",
        authorization_timeout=5.0,
        in_flight_store=store,
    )


def test_registering_a_run_persists_the_thread(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    handler._persist_run(
        thread_ts="111.1",
        channel_id="C1",
        slack_user_id="U1",
        team_id="T1",
        stop_button_ts="222.2",
    )
    row = store.get("111.1")
    assert row is not None
    assert row.status == "running"
    assert row.session_id == "111.1"
    assert row.user_id == "thread-C1"
    assert row.owner_id == handler._replica_id


def test_persistable_auth_context_strips_hmac_fields() -> None:
    ctx = SlackEventHandler._persistable_auth_context(
        {
            "allowed_agents": ["slack_orchestrator"],
            "user_email": "a@b.com",
            "access_level": "write",
            "signature": "deadbeef",
            "nonce": "abc",
            "timestamp": 1,
        },
        channel_id="C1",
        slack_user_id="U1",
    )
    assert ctx is not None
    assert ctx["user_email"] == "a@b.com"
    assert ctx["access_level"] == "write"
    assert ctx["channel_id"] == "C1"
    assert ctx["slack_user_id"] == "U1"
    assert "signature" not in ctx
    assert "nonce" not in ctx
    assert "timestamp" not in ctx


def test_starting_a_run_persists_unsigned_auth_context(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    handler.authorization_service = MagicMock()
    request = NormalizedRequest(
        surface_type=SurfaceType.APP_MENTION,
        channel_id="C1",
        thread_ts="111.1",
        user_id="U1",
        team_id="T1",
        raw_text="hello",
        normalized_query="hello",
    )
    with (
        patch.object(handler, "_get_user_email", return_value="a@b.com"),
        patch.object(
            handler,
            "_check_authorization_with_timeout",
            return_value=(
                True,
                "ok",
                {
                    "access_level": "write",
                    "allowed_agents": ["slack_orchestrator"],
                },
            ),
        ),
        patch(
            "slack_app.handlers.event_handler.sign_auth_data",
            side_effect=lambda data: {
                **data,
                "signature": "deadbeef",
                "nonce": "n",
                "timestamp": 1,
            },
        ),
        patch.object(handler, "_worker_pool") as pool,
    ):
        pool.submit.side_effect = lambda _fn, *_a, **_k: None
        handler._execute_normalized_request(request, say=MagicMock())

    row = store.get("111.1")
    assert row is not None
    assert row.auth_context is not None
    assert row.auth_context["user_email"] == "a@b.com"
    assert row.auth_context["access_level"] == "write"
    assert row.auth_context["channel_id"] == "C1"
    assert row.auth_context["slack_user_id"] == "U1"
    assert "signature" not in row.auth_context
    assert "nonce" not in row.auth_context


def test_second_message_does_not_start_when_store_owns_thread(
    handler: SlackEventHandler, store: InMemoryInFlightStore, allow_all_authorization
) -> None:
    allow_all_authorization(handler)
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
            slack_user_id="U1",
        )
    )
    request = NormalizedRequest(
        surface_type=SurfaceType.APP_MENTION,
        channel_id="C1",
        thread_ts="111.1",
        user_id="U2",
        team_id="T1",
        raw_text="another question",
        normalized_query="another question",
    )
    handler.adk_client.run_agent_stream = MagicMock(
        side_effect=AssertionError("must not start a second run")
    )
    say = MagicMock()

    handler._execute_normalized_request(request, say=say)

    handler.adk_client.run_agent_stream.assert_not_called()
    say.assert_called()


def test_shutdown_does_not_post_request_error(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    stop_event = threading.Event()
    with handler._active_runs_lock:
        handler._active_runs["111.1"] = {
            "stop_event": stop_event,
            "stop_button_ts": "btn",
            "stopped_by": None,
        }
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
        )
    )

    handler.release_for_deploy()

    assert store.get("111.1") is not None
    assert store.get("111.1").status == "interrupted"
    assert stop_event.is_set()
    handler.message_service.send_message.assert_not_called()


def test_shutdown_swallows_request_error_in_handler(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    handler._shutting_down = True
    handler.adk_client.hold_stream_slot = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__enter__ = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__exit__ = MagicMock()
    handler.adk_client.ensure_session = MagicMock()

    def _raise_connect(*_a, **_k):
        raise httpx.ConnectError("cut")
        yield  # pragma: no cover

    handler.adk_client.run_agent_stream = _raise_connect
    handler.message_service.create_streaming_session.return_value = MagicMock()
    turn = InFlightTurn(
        thread_ts="111.1",
        channel_id="C1",
        session_id="111.1",
        user_id="thread-C1",
        slack_user_id="U1",
        team_id="T1",
        status="running",
    )
    handler._process_query_async(
        "",
        "111.1",
        "C1",
        "U1",
        "T1",
        resume_turn=turn,
    )
    handler.message_service.send_message.assert_not_called()


def test_adopt_populates_active_runs_and_sends_resume(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
            slack_user_id="U1",
            team_id="T1",
            stop_button_ts="btn",
            stream_ts="333.3",
            stream_text="hello",
            status="interrupted",
        )
    )
    session = MagicMock()
    handler.message_service.create_streaming_session.return_value = session
    handler.adk_client.hold_stream_slot = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__enter__ = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__exit__ = MagicMock()
    handler.adk_client.ensure_session = MagicMock()
    handler.adk_client.run_agent_stream = MagicMock(return_value=iter([]))

    seen: dict[str, dict] = {}

    def _submit(fn, *args, **kwargs):
        with handler._active_runs_lock:
            seen.update(handler._active_runs)
        return fn(*args, **kwargs)

    with patch.object(handler, "_worker_pool") as pool:
        pool.submit.side_effect = _submit
        handler.adopt_interrupted()

    assert "111.1" in seen
    assert seen["111.1"]["stop_button_ts"] == "btn"
    handler.adk_client.run_agent_stream.assert_called()
    kwargs = handler.adk_client.run_agent_stream.call_args.kwargs
    assert kwargs["resume_session"] is True
    assert kwargs.get("message_parts") in (None, [])
    session.restore.assert_called_once_with("333.3", "hello")
    handler.adk_client.ensure_session.assert_not_called()


def test_adopt_drops_stale_interrupted_turns(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
            status="interrupted",
        )
    )
    # Older than SLACKBOT_TIMEOUT so adopt_interrupted reaps it as stale.
    # Derive the age from the setting so the test survives timeout changes.
    store.rows["111.1"].updated_at = (
        datetime.now(UTC) - timedelta(seconds=settings.SLACKBOT_TIMEOUT + 3600)
    ).isoformat()
    handler.adk_client.run_agent_stream = MagicMock(
        side_effect=AssertionError("must not resume a stale turn")
    )
    handler.adopt_interrupted()
    assert store.get("111.1") is None
    handler.adk_client.run_agent_stream.assert_not_called()


def test_resume_keeps_slack_actor_when_auth_context_omits_it(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
            slack_user_id="U1",
            team_id="T1",
            auth_context={
                "allowed_agents": ["slack_orchestrator"],
                "user_email": "a@b.com",
                "access_level": "write",
            },
            status="interrupted",
        )
    )
    handler.adk_client.hold_stream_slot = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__enter__ = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__exit__ = MagicMock()
    handler.adk_client.ensure_session = MagicMock()
    handler.adk_client.run_agent_stream = MagicMock(return_value=iter([]))
    handler.message_service.create_streaming_session.return_value = MagicMock()

    with patch.object(handler, "_worker_pool") as pool:
        pool.submit.side_effect = lambda fn, *args, **kwargs: fn(*args, **kwargs)
        handler.adopt_interrupted()

    auth = handler.adk_client.run_agent_stream.call_args.kwargs["auth_context"]
    assert auth["slack_user_id"] == "U1"
    assert auth["user_email"] == "a@b.com"
    assert auth["access_level"] == "write"
    assert auth["channel_id"] == "C1"


def test_adopt_picks_up_turn_released_after_startup(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    """maxUnavailable: 0 means the new replica is Ready before old SIGTERM."""
    handler.adopt_interrupted()
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
            slack_user_id="U1",
            team_id="T1",
            stop_button_ts="btn",
            status="interrupted",
        )
    )
    handler.adk_client.hold_stream_slot = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__enter__ = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__exit__ = MagicMock()
    handler.adk_client.ensure_session = MagicMock()
    handler.adk_client.run_agent_stream = MagicMock(return_value=iter([]))
    handler.message_service.create_streaming_session.return_value = MagicMock()

    seen: dict[str, dict] = {}

    def _submit(fn, *args, **kwargs):
        with handler._active_runs_lock:
            seen.update(handler._active_runs)
        return fn(*args, **kwargs)

    with patch.object(handler, "_worker_pool") as pool:
        pool.submit.side_effect = _submit
        handler.adopt_interrupted()

    assert "111.1" in seen
    handler.adk_client.run_agent_stream.assert_called()
    assert (
        handler.adk_client.run_agent_stream.call_args.kwargs["resume_session"] is True
    )


def test_shutdown_swallows_http_status_error(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    handler._shutting_down = True
    handler.adk_client.hold_stream_slot = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__enter__ = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__exit__ = MagicMock()
    handler.adk_client.ensure_session = MagicMock()
    request = httpx.Request("POST", "http://adk/run_sse")

    def _raise_503(*_a, **_k):
        raise httpx.HTTPStatusError(
            "unavailable",
            request=request,
            response=httpx.Response(503, request=request),
        )
        yield  # pragma: no cover

    handler.adk_client.run_agent_stream = _raise_503
    handler.message_service.create_streaming_session.return_value = MagicMock()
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
            slack_user_id="U1",
            team_id="T1",
            status="running",
        ),
    )
    handler.message_service.send_message.assert_not_called()


def test_completed_continue_clears_the_row(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
            status="running",
        )
    )
    handler.adk_client.hold_stream_slot = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__enter__ = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__exit__ = MagicMock()
    handler.adk_client.ensure_session = MagicMock()
    handler.adk_client.run_agent_stream = MagicMock(return_value=iter([]))
    handler.message_service.create_streaming_session.return_value = MagicMock(
        reply_ts=None
    )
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
    assert store.get("111.1") is None


def test_stream_restore_falls_back_to_new_stream_on_append_failure() -> None:
    client = MagicMock()
    client.chat_appendStream.side_effect = [RuntimeError("bad ts"), None]
    client.chat_startStream.return_value = {"ts": "new.1"}
    session = SlackStreamingSession(client, "C1", "111.1")
    session.restore("old.1", "already said")
    session._text_buffer = "more"  # noqa: SLF001
    session._flush_text()
    assert session.reply_ts == "new.1"
    assert client.chat_startStream.called


def test_stop_without_local_run_persists_intent(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
            status="running",
        )
    )
    handler.handle_stop_action("111.1", "U9")
    row = store.get("111.1")
    assert row is not None
    assert row.stop_requested is True
    assert row.stop_requested_by == "U9"


def test_adopt_honors_stop_and_does_not_continue(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
            slack_user_id="U1",
            team_id="T1",
            stop_button_ts="btn",
            stop_requested=True,
            stop_requested_by="U9",
            status="interrupted",
        )
    )
    handler.adk_client.run_agent_stream = MagicMock(
        side_effect=AssertionError("must not continue a stopped turn")
    )
    handler.adopt_interrupted()
    handler.adk_client.run_agent_stream.assert_not_called()
    handler.message_service.send_message.assert_called()
    assert "U9" in handler.message_service.send_message.call_args.kwargs["text"]
    handler.message_service.delete_message.assert_called_once_with("C1", "btn")
    assert store.get("111.1") is None


def test_resume_404_is_not_a_connection_error(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    handler.adk_client.hold_stream_slot = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__enter__ = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__exit__ = MagicMock(
        return_value=False
    )
    handler.adk_client.ensure_session = MagicMock()
    request = httpx.Request("POST", "http://adk/run_sse")

    def _raise_404(*_a, **_k):
        raise httpx.HTTPStatusError(
            "not found",
            request=request,
            response=httpx.Response(404, request=request),
        )
        yield  # pragma: no cover

    handler.adk_client.run_agent_stream = _raise_404
    handler.message_service.create_streaming_session.return_value = MagicMock()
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
            slack_user_id="U1",
            team_id="T1",
            status="running",
        ),
    )
    text = handler.message_service.send_message.call_args.kwargs["text"]
    assert "couldn't continue" in text
    assert "brain" not in text


def test_auth_patch_does_not_wipe_stream(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
            stream_ts="333.3",
            stream_text="hello",
            status="running",
        )
    )
    handler._in_flight.update_auth_context(
        "111.1", {"access_level": "write", "slack_user_id": "U1"}
    )
    row = store.get("111.1")
    assert row is not None
    assert row.stream_ts == "333.3"
    assert row.stream_text == "hello"
    assert row.auth_context["access_level"] == "write"


def test_resume_restores_plan_ts(
    handler: SlackEventHandler, store: InMemoryInFlightStore
) -> None:
    store.upsert(
        InFlightTurn(
            thread_ts="111.1",
            channel_id="C1",
            session_id="111.1",
            user_id="thread-C1",
            slack_user_id="U1",
            team_id="T1",
            plan_ts="plan.1",
            status="interrupted",
        )
    )
    handler.adk_client.hold_stream_slot = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__enter__ = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__exit__ = MagicMock()
    handler.adk_client.ensure_session = MagicMock()
    handler.adk_client.run_agent_stream = MagicMock(return_value=iter([]))
    handler.message_service.create_streaming_session.return_value = MagicMock(
        reply_ts=None
    )
    handler.message_service.send_plan_block = MagicMock()

    with patch.object(handler, "_worker_pool") as pool:
        pool.submit.side_effect = lambda fn, *args, **kwargs: fn(*args, **kwargs)
        handler.adopt_interrupted()

    handler.message_service.send_plan_block.assert_not_called()
