"""Tests for orchestrator confirmation buttons (Confirm / Cancel).

Covers:
- SlackMessageService.send_confirmation_buttons block shape (actions)
- Confirmation action handler: ack, message update, agent trigger
- _detect_confirmation_request pattern matching
"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


# ---------------------------------------------------------------------------
# SlackMessageService.send_confirmation_buttons
# ---------------------------------------------------------------------------


def _make_slack_client() -> MagicMock:
    client = MagicMock()
    client.chat_postMessage = MagicMock(return_value={"ts": "1234.0000", "ok": True})
    client.chat_update = MagicMock(return_value={"ok": True})
    return client


@contextlib.contextmanager
def _deps_with_inline_dispatch():
    """Patch get_deps so the listener's dispatch_async runs its task inline.

    The confirmation listener acks and defers all slow I/O to the handler's
    dispatch pool; tests run that dispatched work synchronously instead.
    """
    with patch("slack_app.listeners.actions.confirmation.get_deps") as mock_deps:
        mock_deps.return_value.handler.dispatch_async.side_effect = (
            lambda fn, *a, **k: fn(*a, **k)
        )
        yield mock_deps


def _make_message_service(slack_client: MagicMock):
    from slack_app.services.message_service import SlackMessageService

    svc = SlackMessageService(client=slack_client)
    svc._http_client = MagicMock()
    return svc


class TestSendConfirmationButtons:
    """Unit tests for SlackMessageService.send_confirmation_buttons."""

    def test_returns_message_ts_on_success(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        ts = svc.send_confirmation_buttons("C123", "1111.0000")
        assert ts == "1234.0000"
        client.chat_postMessage.assert_called_once()

    def test_posts_to_correct_channel_and_thread(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_confirmation_buttons("C999", "9999.0000", metadata={"user_id": "U1"})
        kwargs = client.chat_postMessage.call_args.kwargs
        assert kwargs["channel"] == "C999"
        assert kwargs["thread_ts"] == "9999.0000"

    def test_block_type_is_actions(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_confirmation_buttons("C123", "1111.0000")
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        assert any(b.get("type") == "actions" for b in blocks), (
            f"Expected actions block, got: {[b.get('type') for b in blocks]}"
        )

    def test_has_confirm_and_cancel_buttons(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_confirmation_buttons("C123", "1111.0000")
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        actions_block = next(b for b in blocks if b.get("type") == "actions")
        elements = actions_block["elements"]
        assert len(elements) == 2
        assert elements[0]["action_id"] == "orchestrator_confirm"
        assert elements[1]["action_id"] == "orchestrator_cancel"

    def test_confirm_button_is_primary_style(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_confirmation_buttons("C123", "1111.0000")
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        actions_block = next(b for b in blocks if b.get("type") == "actions")
        confirm_btn = actions_block["elements"][0]
        assert confirm_btn["style"] == "primary"
        assert confirm_btn["text"]["text"] == "Confirm"

    def test_cancel_button_is_danger_style(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_confirmation_buttons("C123", "1111.0000")
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        actions_block = next(b for b in blocks if b.get("type") == "actions")
        cancel_btn = actions_block["elements"][1]
        assert cancel_btn["style"] == "danger"
        assert cancel_btn["text"]["text"] == "Cancel"

    def test_confirm_button_value_contains_decision(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_confirmation_buttons(
            "C123", "1111.0000", metadata={"thread_ts": "1111.0000"}
        )
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        actions_block = next(b for b in blocks if b.get("type") == "actions")
        confirm_value = json.loads(actions_block["elements"][0]["value"])
        assert confirm_value.get("decision") == "confirm"

    def test_cancel_button_value_contains_decision(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        svc.send_confirmation_buttons(
            "C123", "1111.0000", metadata={"thread_ts": "1111.0000"}
        )
        blocks = client.chat_postMessage.call_args.kwargs["blocks"]
        actions_block = next(b for b in blocks if b.get("type") == "actions")
        cancel_value = json.loads(actions_block["elements"][1]["value"])
        assert cancel_value.get("decision") == "cancel"

    def test_returns_none_on_api_error(self) -> None:
        client = _make_slack_client()
        client.chat_postMessage.side_effect = Exception("API error")
        svc = _make_message_service(client)
        result = svc.send_confirmation_buttons("C123", "1111.0000")
        assert result is None


# ---------------------------------------------------------------------------
# _detect_confirmation_request
# ---------------------------------------------------------------------------


class TestDetectConfirmationRequest:
    """Unit tests for the confirmation detection helper."""

    def test_detects_yes_slash_confirm(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert _detect_confirmation_request("Shall I proceed? (Yes / Confirm)")

    def test_detects_yes_confirm_no_spaces(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert _detect_confirmation_request("Please reply Yes/Confirm to proceed.")

    def test_detects_shall_i_proceed(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert _detect_confirmation_request("Shall I proceed?")

    def test_detects_should_i_proceed(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert _detect_confirmation_request("Should I proceed with this plan?")

    def test_detects_please_confirm(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert _detect_confirmation_request("Please confirm to continue.")

    def test_detects_reply_yes(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert _detect_confirmation_request('Reply "Yes" to continue.')

    def test_detects_type_yes(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert _detect_confirmation_request('Type "Yes" to confirm.')

    def test_detects_confirm_to_proceed(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert _detect_confirmation_request("Confirm to proceed with the plan.")

    def test_does_not_match_normal_text(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert not _detect_confirmation_request(
            "I've delegated this to the Business Rules agent."
        )

    def test_does_not_match_empty_text(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert not _detect_confirmation_request("")

    def test_does_not_match_none(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert not _detect_confirmation_request(None)  # type: ignore[arg-type]

    def test_case_insensitive_match(self) -> None:
        from slack_app.handlers.event_handler import _detect_confirmation_request

        assert _detect_confirmation_request("SHALL I PROCEED?")
        assert _detect_confirmation_request("please CONFIRM")


# ---------------------------------------------------------------------------
# handle_confirmation_action
# ---------------------------------------------------------------------------


def _make_confirmation_body(
    action_id: str = "orchestrator_confirm",
    channel_id: str = "C123",
    thread_ts: str = "1111.0000",
    user_id: str = "UUSER",
    team_id: str = "TTEAM",
    message_ts: str = "2222.0000",
) -> dict:
    """Build a mock Slack block_actions body for the confirmation handler."""
    meta = {
        "channel_id": channel_id,
        "thread_ts": thread_ts,
        "user_id": user_id,
        "team_id": team_id,
        "decision": "confirm" if action_id == "orchestrator_confirm" else "cancel",
    }
    return {
        "actions": [{"action_id": action_id, "value": json.dumps(meta)}],
        "channel": {"id": channel_id},
        "user": {"id": user_id},
        "team": {"id": team_id},
        "message": {"ts": message_ts},
    }


class TestHandleConfirmationAction:
    """Unit tests for the confirmation action listener."""

    def test_ack_is_always_called(self) -> None:
        from slack_app.listeners.actions.confirmation import handle_confirmation_action

        ack = MagicMock()
        client = _make_slack_client()
        body = _make_confirmation_body()
        with _deps_with_inline_dispatch():
            handle_confirmation_action(ack=ack, body=body, client=client)
        ack.assert_called_once()

    def test_confirm_updates_button_message(self) -> None:
        from slack_app.listeners.actions.confirmation import handle_confirmation_action

        ack = MagicMock()
        client = _make_slack_client()
        body = _make_confirmation_body(action_id="orchestrator_confirm")
        with _deps_with_inline_dispatch():
            handle_confirmation_action(ack=ack, body=body, client=client)
        client.chat_update.assert_called_once()
        update_kwargs = client.chat_update.call_args.kwargs
        assert update_kwargs["channel"] == "C123"
        assert update_kwargs["ts"] == "2222.0000"

    def test_cancel_updates_button_message(self) -> None:
        from slack_app.listeners.actions.confirmation import handle_confirmation_action

        ack = MagicMock()
        client = _make_slack_client()
        body = _make_confirmation_body(action_id="orchestrator_cancel")
        with _deps_with_inline_dispatch():
            handle_confirmation_action(ack=ack, body=body, client=client)
        client.chat_update.assert_called_once()

    def test_confirm_triggers_agent_run_with_yes(self) -> None:
        from slack_app.listeners.actions.confirmation import handle_confirmation_action

        ack = MagicMock()
        client = _make_slack_client()
        body = _make_confirmation_body(action_id="orchestrator_confirm")
        with _deps_with_inline_dispatch() as mock_deps:
            mock_deps.return_value.handler.handle_confirmation_action = MagicMock()
            handle_confirmation_action(ack=ack, body=body, client=client)
        mock_deps.return_value.handler.handle_confirmation_action.assert_called_once()
        call_kwargs = (
            mock_deps.return_value.handler.handle_confirmation_action.call_args.kwargs
        )
        assert call_kwargs["decision_text"] == "Yes"

    def test_cancel_triggers_agent_run_with_cancel(self) -> None:
        from slack_app.listeners.actions.confirmation import handle_confirmation_action

        ack = MagicMock()
        client = _make_slack_client()
        body = _make_confirmation_body(action_id="orchestrator_cancel")
        with _deps_with_inline_dispatch() as mock_deps:
            mock_deps.return_value.handler.handle_confirmation_action = MagicMock()
            handle_confirmation_action(ack=ack, body=body, client=client)
        mock_deps.return_value.handler.handle_confirmation_action.assert_called_once()
        call_kwargs = (
            mock_deps.return_value.handler.handle_confirmation_action.call_args.kwargs
        )
        assert call_kwargs["decision_text"] == "Cancel"

    def test_missing_metadata_does_not_crash(self) -> None:
        from slack_app.listeners.actions.confirmation import handle_confirmation_action

        ack = MagicMock()
        client = _make_slack_client()
        body = {
            "actions": [{"action_id": "orchestrator_confirm", "value": "invalid"}],
            "user": {"id": "U1"},
            "team": {"id": "T1"},
            "message": {"ts": "2222.0000"},
        }
        with _deps_with_inline_dispatch():
            handle_confirmation_action(ack=ack, body=body, client=client)
        ack.assert_called_once()


# ---------------------------------------------------------------------------
# Confirm click vs in-flight overlap
# ---------------------------------------------------------------------------


def _confirmation_event() -> dict:
    return {
        "content": {
            "role": "model",
            "parts": [{"text": "Shall I proceed? (Yes / Confirm)"}],
        }
    }


def _handler_with_in_flight():
    from slack_app.handlers.event_handler import SlackEventHandler
    from slack_app.in_flight import InFlightTurn, InMemoryInFlightStore

    store = InMemoryInFlightStore()
    handler = SlackEventHandler(
        message_service=MagicMock(),
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id="UBOT",
        authorization_timeout=5.0,
        in_flight_store=store,
    )
    handler.adk_client.hold_stream_slot = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__enter__ = MagicMock()
    handler.adk_client.hold_stream_slot.return_value.__exit__ = MagicMock()
    handler.adk_client.ensure_session = MagicMock()
    handler.adk_client.run_agent_stream = MagicMock(
        return_value=iter([_confirmation_event()])
    )
    handler.message_service.create_streaming_session.return_value = MagicMock(
        reply_ts=None
    )
    store.upsert(
        InFlightTurn(
            thread_ts="1111.0000",
            channel_id="C123",
            session_id="1111.0000",
            user_id="thread-C123",
            slack_user_id="UUSER",
            team_id="TTEAM",
        )
    )
    return handler, store


def _run_confirmation_turn(handler) -> None:
    stop_event = threading.Event()
    with handler._active_runs_lock:
        handler._active_runs["1111.0000"] = {
            "stop_event": stop_event,
            "stop_button_ts": "stop.1",
            "stopped_by": None,
        }
    with patch(
        "slack_app.handlers.event_handler._resolve_channel_name",
        return_value="test-channel",
    ):
        handler._process_query_async(
            "implement the spec",
            "1111.0000",
            "C123",
            "UUSER",
            "TTEAM",
            stop_event=stop_event,
        )


class TestConfirmationButtonsAfterInFlightRelease:
    """Confirm buttons must appear only after the turn has released the thread."""

    def test_buttons_posted_after_in_flight_released(self) -> None:
        handler, store = _handler_with_in_flight()
        owned_when_posted: list[bool] = []

        def _capture_owned(**_kwargs):
            owned_when_posted.append(store.is_owned("1111.0000"))
            return "3333.0000"

        handler.message_service.send_confirmation_buttons.side_effect = _capture_owned
        _run_confirmation_turn(handler)

        handler.message_service.send_confirmation_buttons.assert_called_once()
        assert owned_when_posted == [False]
        assert store.get("1111.0000") is None

    def test_confirm_click_when_buttons_appear_starts_a_new_run(
        self, allow_all_authorization
    ) -> None:
        """A Confirm click at button-post time must not get STILL_PROCESSING."""
        handler, _store = _handler_with_in_flight()
        allow_all_authorization(handler)
        submitted: list[object] = []
        notices: list[str] = []

        def _on_buttons(**_kwargs):
            handler.handle_confirmation_action(
                channel_id="C123",
                thread_ts="1111.0000",
                user_id="UUSER",
                team_id="TTEAM",
                decision_text="Yes",
            )
            return "3333.0000"

        handler.message_service.send_confirmation_buttons.side_effect = _on_buttons
        handler.message_service.send_message.side_effect = lambda **kw: notices.append(
            kw.get("text") or ""
        )
        handler._worker_pool.submit = (  # type: ignore[method-assign]
            lambda _fn, *args, **_k: submitted.append(args) or None
        )
        _run_confirmation_turn(handler)

        assert submitted, "Confirm must start a new agent run"
        assert all("still working" not in (text or "").lower() for text in notices)

    def test_shutdown_does_not_post_confirmation_buttons(self) -> None:
        handler, _store = _handler_with_in_flight()
        handler._shutting_down = True
        _run_confirmation_turn(handler)
        handler.message_service.send_confirmation_buttons.assert_not_called()
