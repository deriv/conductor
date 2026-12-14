"""Tests for DM handling under Slack's agent messaging experience.

Bolt's ``Assistant`` middleware only claims a ``message.im`` event once it
carries a ``thread_ts``.  In agent mode the app no longer seeds the DM with an
``assistant_app_thread`` root message, so the opening message of every
conversation is the user's own top-level message and arrives with no
``thread_ts``.  Those events fall through to ``handle_message``, which must
route them into the agent path instead of dropping them.

Covers:
- A root DM (no ``thread_ts``) starts an agent run.
- The thread is opened via ``assistant.threads.setStatus`` so replies thread.
- A thread title is derived and set through the native SDK wrapper.
- ``message_changed`` / ``message_deleted`` DM sub-events never start a run.
- Bot-authored DMs are still ignored.
- Channel messages keep their existing no-op behaviour.
"""

from unittest.mock import MagicMock, patch

import pytest

from slack_app.handlers.event_handler import SlackEventHandler, SurfaceType

BOT_ID = "UBOT123"
DM_CHANNEL = "D0ROOTDM"
CHANNEL = "CCHANNEL"
USER_ID = "UUSER"
ROOT_TS = "1111111111.000002"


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


def _make_dm_event(
    text: str = "deploy the business rules PR please",
    subtype: str | None = None,
    thread_ts: str | None = None,
    user: str = USER_ID,
    bot_id: str | None = None,
) -> dict:
    event: dict = {
        "type": "message",
        "channel_type": "im",
        "channel": DM_CHANNEL,
        "user": user,
        "ts": ROOT_TS,
        "text": text,
    }
    if subtype is not None:
        event["subtype"] = subtype
    if thread_ts is not None:
        event["thread_ts"] = thread_ts
    if bot_id is not None:
        event["bot_id"] = bot_id
    return event


class TestRootDirectMessageIsRouted:
    """A top-level DM must reach the agent path, not be silently dropped."""

    def test_root_dm_starts_agent_run(self, handler) -> None:
        event = _make_dm_event()
        ack = MagicMock()

        with patch.object(handler, "_execute_normalized_request") as execute:
            handler.handle_message(event, MagicMock(), ack, team_id="T1")

        # ack is owned by the listener wrapper (see test_fast_dispatch.py)
        execute.assert_called_once()
        request = execute.call_args.args[0]
        assert request.surface_type is SurfaceType.DIRECT_MESSAGE  # nosec
        assert request.channel_id == DM_CHANNEL  # nosec
        # The user's own message is the thread root.
        assert request.thread_ts == ROOT_TS  # nosec
        assert request.is_thread is False  # nosec
        assert request.team_id == "T1"  # nosec
        # No Bolt-scoped say exists on this path.
        assert execute.call_args.kwargs["say"] is None  # nosec

    def test_thread_is_opened_with_set_status(self, handler) -> None:
        """setStatus both shows the indicator and opens the thread in agent mode."""
        event = _make_dm_event()

        with (
            patch.object(handler, "_execute_normalized_request"),
            patch("slack_app.handlers.event_handler.settings") as mock_settings,
        ):
            mock_settings.SLACK_STATUS_ENABLED = True
            mock_settings.SLACK_STATUS_MESSAGE = "is generating response..."
            handler.handle_message(event, MagicMock(), MagicMock())

        handler.status_service.set_thread_status.assert_called_once_with(
            channel_id=DM_CHANNEL,
            thread_ts=ROOT_TS,
            status="is generating response...",
        )

    def test_thread_title_set_via_native_wrapper(self, handler) -> None:
        event = _make_dm_event()

        with patch.object(handler, "_execute_normalized_request"):
            handler.handle_message(event, MagicMock(), MagicMock())

        handler.message_service.set_thread_title.assert_called_once()
        kwargs = handler.message_service.set_thread_title.call_args.kwargs
        assert kwargs["channel_id"] == DM_CHANNEL  # nosec
        assert kwargs["thread_ts"] == ROOT_TS  # nosec
        assert kwargs["title"]  # nosec

    def test_file_share_dm_is_routed(self, handler) -> None:
        """``file_share`` is a real user message — Bolt accepts it too."""
        event = _make_dm_event(subtype="file_share")

        with patch.object(handler, "_execute_normalized_request") as execute:
            handler.handle_message(event, MagicMock(), MagicMock())

        execute.assert_called_once()

    def test_empty_dm_gets_an_explanatory_reply(self, handler) -> None:
        """A DM with neither text nor files is answered, not dropped silently."""
        event = _make_dm_event(text="")

        with patch.object(handler, "_execute_normalized_request") as execute:
            handler.handle_message(event, MagicMock(), MagicMock())

        execute.assert_not_called()
        handler.message_service.send_message.assert_called_once()
        kwargs = handler.message_service.send_message.call_args.kwargs
        assert kwargs["channel"] == DM_CHANNEL  # nosec
        assert kwargs["thread_ts"] == ROOT_TS  # nosec


class TestNonPromptDirectMessagesAreIgnored:
    """Only genuine new user messages may start a run."""

    @pytest.mark.parametrize("subtype", ["message_changed", "message_deleted"])
    def test_message_sub_events_do_not_start_a_run(self, handler, subtype) -> None:
        event = _make_dm_event(subtype=subtype)

        with patch.object(handler, "_execute_normalized_request") as execute:
            handler.handle_message(event, MagicMock(), MagicMock())

        execute.assert_not_called()
        handler.status_service.set_thread_status.assert_not_called()

    def test_bot_authored_dm_is_ignored(self, handler) -> None:
        event = _make_dm_event(user="UWORKFLOW", bot_id="BWORKFLOW")

        with patch.object(handler, "_execute_normalized_request") as execute:
            handler.handle_message(event, MagicMock(), MagicMock())

        execute.assert_not_called()

    def test_bots_own_dm_is_ignored(self, handler) -> None:
        event = _make_dm_event(user=BOT_ID)

        with patch.object(handler, "_execute_normalized_request") as execute:
            handler.handle_message(event, MagicMock(), MagicMock())

        execute.assert_not_called()


class TestChannelMessagesUnaffected:
    """The DM branch must not change channel/group message handling."""

    def test_channel_message_is_still_a_no_op(self, handler) -> None:
        event = {
            "type": "message",
            "channel_type": "channel",
            "channel": CHANNEL,
            "user": USER_ID,
            "ts": ROOT_TS,
            "text": "just chatting",
        }
        say = MagicMock()

        with patch.object(handler, "_execute_normalized_request") as execute:
            handler.handle_message(event, say, MagicMock())

        execute.assert_not_called()
        say.assert_not_called()
        handler.message_service.set_thread_title.assert_not_called()


class TestAssistantMiddlewarePathStillWorks:
    """Threaded DMs continue to flow through the Bolt Assistant middleware."""

    def test_threaded_dm_uses_bolt_helpers(self, handler) -> None:
        event = _make_dm_event(thread_ts=ROOT_TS)
        say = MagicMock()
        set_title = MagicMock()

        with patch.object(handler, "_execute_normalized_request") as execute:
            handler.handle_assistant_user_message(
                event=event,
                say=say,
                set_status=MagicMock(),
                set_title=set_title,
                team_id="T1",
            )

        execute.assert_called_once()
        assert execute.call_args.kwargs["say"] is say  # nosec
        request = execute.call_args.args[0]
        assert request.surface_type is SurfaceType.DIRECT_MESSAGE  # nosec
        # Reply inside an existing thread — no re-titling.
        assert request.is_thread is True  # nosec
        set_title.assert_not_called()

    def test_assistant_thread_first_message_sets_title_via_bolt(self, handler) -> None:
        """Assistant-container first message keeps using Bolt's set_title helper."""
        event = {
            "type": "message",
            "channel": DM_CHANNEL,
            "user": USER_ID,
            "ts": ROOT_TS,
            "text": "hello there",
        }
        set_title = MagicMock()

        with patch.object(handler, "_execute_normalized_request"):
            handler.handle_assistant_user_message(
                event=event,
                say=MagicMock(),
                set_status=MagicMock(),
                set_title=set_title,
            )

        set_title.assert_called_once()
        assert set_title.call_args.kwargs["title"]  # nosec
        handler.message_service.set_thread_title.assert_not_called()
