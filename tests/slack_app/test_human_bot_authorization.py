"""Humans in bot-started threads must use Okta auth, not bot whitelist paths."""

from concurrent.futures import Future
from unittest.mock import MagicMock, patch

import pytest

from slack_app.handlers.event_handler import (
    SlackEventHandler,
    SurfaceType,
    _is_human_slack_user,
)


def _completed_future(result: object) -> Future:
    fut = Future()
    fut.set_result(result)
    return fut


@pytest.fixture
def handler():
    auth_service = MagicMock()
    auth_service.check_user_authorization.return_value = (
        True,
        "Full access granted",
        {
            "user_email": "alice@example.com",
            "access_level": "write",
            "allowed_agents": "all",
        },
    )
    h = SlackEventHandler(
        message_service=MagicMock(),
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=auth_service,
        bot_user_id="UBOT",
        authorization_timeout=5.0,
    )
    return h


class TestIsHumanSlackUser:
    def test_u_prefix_is_human(self) -> None:
        assert _is_human_slack_user("U0000000063") is True

    def test_w_prefix_is_human(self) -> None:
        assert _is_human_slack_user("W01234567") is True

    def test_bot_prefix_is_not_human(self) -> None:
        assert _is_human_slack_user("B0000000015") is False


class TestHumanMentionInBotThread:
    def test_human_with_app_id_uses_okta_not_bot_whitelist(self, handler) -> None:
        """app_id on a human @mention must not grant bot whitelist auth."""
        request = handler._build_normalized_request(
            {
                "user": "U0000000063",
                "app_id": "A0000000001",
                "channel": "CCHANNEL",
                "ts": "111.111",
                "thread_ts": "100.000",
                "text": "<@UBOT> trigger smoke",
            },
            surface_type=SurfaceType.APP_MENTION,
            auth_data={
                "allowed_agents": ["slack_orchestrator"],
                "user_email": "other@example.com",
                "access_level": "access_request",
                "signature": "stale",
            },
        )[0]
        assert request is not None
        assert request.bot_id is None  # nosec

        handler._get_user_email = MagicMock(return_value="alice@example.com")

        with (
            patch("slack_app.handlers.event_handler.settings") as mock_settings,
            patch(
                "slack_app.handlers.event_handler.sign_auth_data",
                side_effect=lambda data: {**data, "signed": True},
            ),
            patch.object(
                handler._worker_pool,
                "submit",
                side_effect=lambda fn, *args, **kwargs: (
                    _completed_future(fn(*args, **kwargs))
                    if fn is not handler._process_query_async
                    else None
                ),
            ),
        ):
            mock_settings.SLACK_BOTS_USER_ID = "A0000000001"
            mock_settings.SLACK_BOTS_DEFAULT_ALLOWED_AGENTS = "release_automation"
            mock_settings.SLACK_BOTS_DEFAULT_ACCESS_LEVEL = "write"
            handler._execute_normalized_request(request)

        handler._get_user_email.assert_called_once_with("U0000000063")
        handler.authorization_service.check_user_authorization.assert_called_once_with(
            "alice@example.com"
        )

    def test_whitelisted_bot_still_bypasses_okta(self, handler) -> None:
        request = handler._build_normalized_request(
            {
                "bot_id": "B0000000015",
                "channel": "CCHANNEL",
                "ts": "111.111",
                "text": "<@UBOT> release handoff",
            },
            surface_type=SurfaceType.APP_MENTION,
        )[0]
        assert request is not None

        with (
            patch("slack_app.handlers.event_handler.settings") as mock_settings,
            patch(
                "slack_app.handlers.event_handler.sign_auth_data",
                side_effect=lambda data: {**data, "signed": True},
            ) as sign_mock,
            patch.object(
                handler._worker_pool,
                "submit",
                side_effect=lambda fn, *args, **kwargs: None,
            ),
        ):
            mock_settings.SLACK_BOTS_USER_ID = "B0000000015"
            mock_settings.SLACK_BOTS_DEFAULT_ALLOWED_AGENTS = "release_automation"
            mock_settings.SLACK_BOTS_DEFAULT_ACCESS_LEVEL = "write"
            mock_settings.SLACK_BOTS_SCOPES = {}
            handler._execute_normalized_request(request)

        sign_mock.assert_called_once()
        handler.authorization_service.check_user_authorization.assert_not_called()

    def test_whitelisted_bot_with_u_user_bypasses_okta_not_email(self, handler) -> None:
        """Claude/Release Activity post with U-bot-user + B-bot_id; must whitelist."""
        request = handler._build_normalized_request(
            {
                "user": "U09HUTCLAUDE",
                "bot_id": "B0000000004",
                "channel": "CCHANNEL",
                "ts": "111.111",
                "text": "<@UBOT> ping — check you're working",
            },
            surface_type=SurfaceType.APP_MENTION,
        )[0]
        assert request is not None
        assert request.user_id == "U09HUTCLAUDE"  # nosec
        assert request.bot_id == "B0000000004"  # nosec

        handler._get_user_email = MagicMock(return_value=None)

        with (
            patch("slack_app.handlers.event_handler.settings") as mock_settings,
            patch(
                "slack_app.handlers.event_handler.sign_auth_data",
                side_effect=lambda data: {**data, "signed": True},
            ) as sign_mock,
            patch.object(
                handler._worker_pool,
                "submit",
                side_effect=lambda fn, *args, **kwargs: None,
            ),
        ):
            mock_settings.SLACK_BOTS_USER_ID = "B0000000004,B0000000015"
            mock_settings.SLACK_BOTS_DEFAULT_ALLOWED_AGENTS = "release_automation"
            mock_settings.SLACK_BOTS_DEFAULT_ACCESS_LEVEL = "write"
            mock_settings.SLACK_BOTS_SCOPES = {}
            handler._execute_normalized_request(request)

        sign_mock.assert_called_once()
        handler._get_user_email.assert_not_called()
        handler.authorization_service.check_user_authorization.assert_not_called()
        # Must not surface the misleading "couldn't retrieve your email" path.
        handler.message_service.send_message.assert_not_called()

    def test_non_whitelisted_u_bot_denied_not_email_error(self, handler) -> None:
        """U-prefixed bot user + bot_id must not fall through to email lookup."""
        request = handler._build_normalized_request(
            {
                "user": "U09HUTCLAUDE",
                "bot_id": "B0000000004",
                "channel": "CCHANNEL",
                "ts": "111.111",
                "text": "<@UBOT> ping",
            },
            surface_type=SurfaceType.APP_MENTION,
        )[0]
        assert request is not None

        handler._get_user_email = MagicMock(return_value=None)

        with (
            patch("slack_app.handlers.event_handler.settings") as mock_settings,
            patch.object(
                handler._worker_pool,
                "submit",
                side_effect=lambda fn, *args, **kwargs: None,
            ),
        ):
            mock_settings.SLACK_BOTS_USER_ID = "B0OTHERBOT"
            mock_settings.SLACK_BOTS_SCOPES = {}
            handler._execute_normalized_request(request)

        handler._get_user_email.assert_not_called()
        handler.message_service.send_message.assert_called_once()
        sent_text = handler.message_service.send_message.call_args.kwargs["text"]
        assert "not authorized" in sent_text
        assert "email address" not in sent_text
