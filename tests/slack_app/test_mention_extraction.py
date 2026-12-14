"""Tests for @mention text extraction in SlackEventHandler.handle_app_mention."""

from unittest.mock import MagicMock, patch

import pytest

from slack_app.handlers.event_handler import SlackEventHandler

BOT_ID = "U12345"
OTHER_USER_ID = "UOTHER"


def _mock_user_lookup(handler: SlackEventHandler, names: dict[str, str]) -> None:
    """Stub users.info to return display names for the given Slack user IDs."""

    def _users_info(*, user: str) -> dict:
        display_name = names.get(user, "unknown")
        return {
            "ok": True,
            "user": {
                "name": display_name,
                "profile": {
                    "display_name": display_name,
                    "real_name": display_name,
                },
            },
        }

    handler.message_service.client.users_info.side_effect = _users_info


@pytest.fixture
def handler(allow_all_authorization):
    """SlackEventHandler with all external dependencies mocked."""
    message_service = MagicMock()
    h = SlackEventHandler(
        message_service=message_service,
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id=BOT_ID,
        authorization_timeout=5.0,
    )
    allow_all_authorization(h)
    return h


def _captured_user_query(handler: SlackEventHandler, raw_text: str) -> str:
    """Call handle_app_mention and return the user_query passed to _process_query_async."""
    event = {
        "user": "UUSER",
        "channel": "CCHANNEL",
        "ts": "1234567890.000001",
        "text": raw_text,
    }
    captured: dict = {}

    def fake_process(user_query, *args, **kwargs) -> None:
        captured["user_query"] = user_query

    with (
        patch.object(handler, "_process_query_async", side_effect=fake_process),
        # ``_execute_normalized_request`` dispatches via a ThreadPoolExecutor
        # rather than a raw ``threading.Thread``; run the submitted work
        # synchronously so the test can inspect the captured query directly.
        patch.object(
            handler._worker_pool,
            "submit",
            side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs),
        ),
    ):
        handler.handle_app_mention(event, say=MagicMock(), ack=MagicMock())

    return captured.get("user_query", "")


class TestMentionExtraction:
    """Verify that text before and after the @mention is preserved."""

    def test_text_after_mention_only(self, handler) -> None:
        """Classic case: @bot something."""
        assert _captured_user_query(handler, f"<@{BOT_ID}> something") == "something"  # nosec

    def test_text_before_mention(self, handler) -> None:
        """Text precedes the mention: ABCD @bot something."""
        assert (
            _captured_user_query(handler, f"ABCD <@{BOT_ID}> something")
            == "ABCD something"
        )  # nosec

    def test_text_before_mention_only(self, handler) -> None:
        """Text only before the mention with no trailing content."""
        assert _captured_user_query(handler, f"ABCD <@{BOT_ID}>") == "ABCD"  # nosec

    def test_multiple_spaces_normalized(self, handler) -> None:
        """Extra whitespace around the removed mention is collapsed."""
        assert (
            _captured_user_query(handler, f"hello   <@{BOT_ID}>   world")
            == "hello world"
        )  # nosec

    def test_other_user_mentions_resolved_to_names(self, handler) -> None:
        """Mentions of other users are expanded to @display_name (<@UID>)."""
        _mock_user_lookup(handler, {OTHER_USER_ID: "alice"})
        result = _captured_user_query(
            handler, f"<@{BOT_ID}> cc <@{OTHER_USER_ID}> please help"
        )
        assert "alice" in result  # nosec
        assert (
            f"<@{OTHER_USER_ID}>" in result
        )  # Slack ID preserved for mentioning  # nosec
        assert result == f"cc @alice (<@{OTHER_USER_ID}>) please help"  # nosec

    def test_multiple_bot_mentions_all_removed(self, handler) -> None:
        """All occurrences of the bot mention are stripped."""
        assert (
            _captured_user_query(handler, f"<@{BOT_ID}> first <@{BOT_ID}> second")
            == "first second"
        )  # nosec

    def test_fallback_without_bot_user_id(self, allow_all_authorization) -> None:
        """When bot_user_id is None, first <@...> mention is removed."""
        no_id_handler = SlackEventHandler(
            message_service=MagicMock(),
            status_service=MagicMock(),
            adk_client=MagicMock(),
            bot_user_id=None,
            authorization_timeout=5.0,
        )
        allow_all_authorization(no_id_handler)
        assert (
            _captured_user_query(no_id_handler, "<@UNKNOWN> some query") == "some query"
        )  # nosec

    def test_fallback_preserves_text_before_mention(
        self, allow_all_authorization
    ) -> None:
        """Fallback path also preserves text before the mention."""
        no_id_handler = SlackEventHandler(
            message_service=MagicMock(),
            status_service=MagicMock(),
            adk_client=MagicMock(),
            bot_user_id=None,
            authorization_timeout=5.0,
        )
        allow_all_authorization(no_id_handler)
        assert (
            _captured_user_query(no_id_handler, "ABCD <@UNKNOWN> something")
            == "ABCD something"
        )  # nosec
