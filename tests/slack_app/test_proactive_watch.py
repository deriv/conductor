"""Tests for proactive channel watch behavior."""

from unittest.mock import MagicMock, patch

import pytest

from slack_app.handlers.event_handler import SlackEventHandler
from slack_app.handlers.proactive_watch import (
    ProactiveWatchState,
    process_proactive_message,
)

BOT_ID = "UBOT123"
CHANNEL = "CWATCH01"
THREAD_TS = "1111111111.000001"
USER_ID = "UUSER"


@pytest.fixture
def handler():
    h = SlackEventHandler(
        message_service=MagicMock(),
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=MagicMock(),
        bot_user_id=BOT_ID,
        authorization_timeout=5.0,
    )
    h._proactive_watch_channels = frozenset({CHANNEL})
    return h


def _event(text: str = "How do I add a migration?", **kwargs) -> dict:
    base = {
        "user": USER_ID,
        "channel": CHANNEL,
        "ts": "1111111111.000099",
        "text": text,
    }
    base.update(kwargs)
    return base


class TestProactiveWatchState:
    def test_dedupe_second_event(self) -> None:
        state = ProactiveWatchState()
        assert state.mark_seen(CHANNEL, "1.0") is True
        assert state.mark_seen(CHANNEL, "1.0") is False


class TestProcessProactiveMessage:
    def test_unauthorized_sends_nothing(self, handler) -> None:
        handler._get_user_email = MagicMock(return_value="user@example.com")
        handler._check_authorization_with_timeout = MagicMock(
            return_value=(False, "denied", {})
        )

        process_proactive_message(handler, _event())

        handler.adk_client.classify_proactive_message.assert_not_called()
        handler.message_service.send_message.assert_not_called()
        handler._execute_normalized_request = MagicMock()
        handler._execute_normalized_request.assert_not_called()

    def test_low_confidence_no_orchestrator(self, handler) -> None:
        handler._get_user_email = MagicMock(return_value="user@example.com")
        handler._check_authorization_with_timeout = MagicMock(
            return_value=(
                True,
                "ok",
                {"allowed_agents": ["slack_orchestrator"], "access_level": "read"},
            )
        )
        handler.adk_client.classify_proactive_message.return_value = {
            "action": "suggest",
            "confidence": 0.5,
            "summary": "weak",
            "user_visible_one_liner": "maybe help",
        }
        handler._execute_normalized_request = MagicMock()

        with patch(
            "slack_app.handlers.proactive_watch.sign_auth_data",
            return_value={"signed": True},
        ):
            process_proactive_message(handler, _event())

        handler._execute_normalized_request.assert_not_called()
        handler.message_service.send_message.assert_not_called()

    def test_high_confidence_starts_orchestrator(self, handler) -> None:
        handler._get_user_email = MagicMock(return_value="user@example.com")
        handler._check_authorization_with_timeout = MagicMock(
            return_value=(
                True,
                "ok",
                {"allowed_agents": ["slack_orchestrator"], "access_level": "read"},
            )
        )
        handler.adk_client.classify_proactive_message.return_value = {
            "action": "suggest",
            "confidence": 0.9,
            "summary": "migration",
            "user_visible_one_liner": "The spec agent can help.",
        }
        handler._execute_normalized_request = MagicMock()

        with patch(
            "slack_app.handlers.proactive_watch.sign_auth_data",
            return_value={"signed": True},
        ):
            process_proactive_message(handler, _event())

        handler._execute_normalized_request.assert_called_once()
        request = handler._execute_normalized_request.call_args.args[0]
        assert request.channel_id == CHANNEL
        assert request.thread_ts == "1111111111.000099"
        assert request.normalized_query == "How do I add a migration?"
        handler.message_service.send_message.assert_not_called()

    def test_short_message_still_classified(self, handler) -> None:
        handler._get_user_email = MagicMock(return_value="user@example.com")
        handler._check_authorization_with_timeout = MagicMock(
            return_value=(True, "ok", {"allowed_agents": [], "access_level": "read"})
        )
        handler.adk_client.classify_proactive_message.return_value = {
            "action": "ignore",
            "confidence": 0.0,
            "summary": "",
            "user_visible_one_liner": "",
        }
        handler._execute_normalized_request = MagicMock()

        with patch(
            "slack_app.handlers.proactive_watch.sign_auth_data",
            return_value={"signed": True},
        ):
            process_proactive_message(handler, _event(text="ok"))

        handler.adk_client.classify_proactive_message.assert_called_once()
        handler._execute_normalized_request.assert_not_called()

    def test_explicit_mention_skipped(self, handler) -> None:
        handler.adk_client.classify_proactive_message = MagicMock()
        process_proactive_message(
            handler,
            _event(text=f"hey <@{BOT_ID}> help"),
        )
        handler.adk_client.classify_proactive_message.assert_not_called()


class TestSettingsProactiveChannels:
    def test_slack_proactive_watch_channel_ids(self) -> None:
        from src.config.settings import Settings

        s = Settings(
            SLACK_PROACTIVE_WATCH_CHANNEL_IDS="C1, C2 ,C3",
            SLACK_PROACTIVE_CLASSIFY_ENABLED=True,
        )
        assert s.slack_proactive_watch_channel_ids == frozenset({"C1", "C2", "C3"})
        assert s.slack_proactive_enabled is True

    def test_disabled_when_switch_off(self) -> None:
        from src.config.settings import Settings

        s = Settings(
            SLACK_PROACTIVE_WATCH_CHANNEL_IDS="C1",
            SLACK_PROACTIVE_CLASSIFY_ENABLED=False,
        )
        assert s.slack_proactive_enabled is False

    def test_confidence_threshold_default(self) -> None:
        from src.config.settings import Settings

        s = Settings()
        assert s.SLACK_PROACTIVE_CONFIDENCE_THRESHOLD == 0.75
