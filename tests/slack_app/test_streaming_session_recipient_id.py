"""One streaming path for every sender; invalid recipients are normalized first.

``chat.startStream`` only accepts ``U…`` / ``W…`` ``recipient_user_id``.
Bot/workflow events often pass ``B…`` or ``"unknown"`` — those are substituted
with the app ``bot_user_id`` so the same startStream → stopStream
(markdown_text + BlockFormatter rich blocks) path runs for humans and bots.

Tables stay in ``markdown_text`` for Slack's native stream renderer (links
intact). Block Kit ``table`` blocks are only used on the postMessage fallback.
"""

from unittest.mock import MagicMock

from slack_app.formatters import BlockFormatter
from slack_app.services.message_service import (
    SlackStreamingSession,
    _stream_markdown_and_rich_blocks,
)


class TestRecipientUserIdSanitization:
    def test_invalid_id_falls_back_to_bot_user_id(self) -> None:
        session = SlackStreamingSession(
            MagicMock(),
            "C1",
            "100.0",
            recipient_user_id="B0000000015",
            bot_user_id="U0BOTUSER1",
        )
        assert session._recipient_user_id == "U0BOTUSER1"

    def test_unknown_placeholder_falls_back_to_bot_user_id(self) -> None:
        session = SlackStreamingSession(
            MagicMock(),
            "C1",
            "100.0",
            recipient_user_id="unknown",
            bot_user_id="U0BOTUSER1",
        )
        assert session._recipient_user_id == "U0BOTUSER1"

    def test_invalid_id_without_bot_user_id_fallback_is_empty(self) -> None:
        session = SlackStreamingSession(
            MagicMock(), "C1", "100.0", recipient_user_id="B0000000015"
        )
        assert session._recipient_user_id == ""

    def test_invalid_bot_user_id_fallback_is_ignored(self) -> None:
        session = SlackStreamingSession(
            MagicMock(),
            "C1",
            "100.0",
            recipient_user_id="unknown",
            bot_user_id="B0NOTAVALIDID",
        )
        assert session._recipient_user_id == ""

    def test_valid_u_prefixed_id_is_kept(self) -> None:
        session = SlackStreamingSession(
            MagicMock(), "C1", "100.0", recipient_user_id="U0000000063"
        )
        assert session._recipient_user_id == "U0000000063"

    def test_valid_w_prefixed_id_is_kept(self) -> None:
        session = SlackStreamingSession(
            MagicMock(), "C1", "100.0", recipient_user_id="W01234567"
        )
        assert session._recipient_user_id == "W01234567"

    def test_empty_id_stays_empty(self) -> None:
        session = SlackStreamingSession(MagicMock(), "C1", "100.0")
        assert session._recipient_user_id == ""


class TestUnifiedStreamStopPath:
    def test_invalid_and_valid_recipients_use_same_stop_path(self) -> None:
        body = (
            "**Status:** done\n\n"
            "| Col | Link |\n"
            "| --- | --- |\n"
            "| a | [docs](https://example.com) |\n"
        )

        def _run(recipient: str, bot_user_id: str = "") -> tuple[MagicMock, dict]:
            client = MagicMock()
            client.chat_startStream.return_value = {"ts": "200.0"}
            session = SlackStreamingSession(
                client,
                "C1",
                "100.0",
                recipient_user_id=recipient,
                bot_user_id=bot_user_id,
            )
            session.stop(markdown_text=body)
            client.chat_startStream.assert_called_once()
            client.chat_stopStream.assert_called_once()
            client.chat_postMessage.assert_not_called()
            return client, client.chat_stopStream.call_args.kwargs

        bot_client, bot_kwargs = _run("B0000000015", bot_user_id="U0BOTUSER1")
        human_client, human_kwargs = _run("U0000000063")

        assert bot_client.chat_startStream.call_args.kwargs["recipient_user_id"] == (
            "U0BOTUSER1"
        )
        assert human_client.chat_startStream.call_args.kwargs["recipient_user_id"] == (
            "U0000000063"
        )
        assert bot_kwargs["markdown_text"] == human_kwargs["markdown_text"]
        assert "**Status:** done" in bot_kwargs["markdown_text"]
        # Tables stay in native markdown_text (links intact); not Block Kit tables.
        assert "| Col | Link |" in bot_kwargs["markdown_text"]
        assert "[docs](https://example.com)" in bot_kwargs["markdown_text"]
        assert not any(b.get("type") == "table" for b in bot_kwargs.get("blocks") or [])
        assert not any(
            b.get("type") == "table" for b in human_kwargs.get("blocks") or []
        )

    def test_table_only_reply_stays_in_markdown_text(self) -> None:
        client = MagicMock()
        client.chat_startStream.return_value = {"ts": "200.0"}
        session = SlackStreamingSession(
            client, "C1", "100.0", recipient_user_id="U0000000063"
        )
        table = "| Col | Val |\n| --- | --- |\n| a | 1 |\n"
        session.stop(markdown_text=table)

        kwargs = client.chat_stopStream.call_args.kwargs
        assert "| Col | Val |" in (kwargs.get("markdown_text") or "")
        assert not any(b.get("type") == "table" for b in kwargs.get("blocks") or [])

    def test_fallback_post_chunked_captures_reply_ts(self) -> None:
        client = MagicMock()
        client.chat_startStream.side_effect = RuntimeError("stream unavailable")
        client.chat_postMessage.return_value = MagicMock(
            get=MagicMock(return_value="300.0")
        )
        session = SlackStreamingSession(
            client, "C1", "100.0", recipient_user_id="U0000000063"
        )
        session.stop(markdown_text="hello **world**")

        client.chat_postMessage.assert_called()
        assert session.reply_ts == "300.0"


class TestStreamMarkdownAndRichBlocks:
    def test_tables_stay_in_markdown_not_blocks(self) -> None:
        text, rich = _stream_markdown_and_rich_blocks(
            "**Hi**\n\n| A | B |\n| --- | --- |\n| 1 | [x](https://example.com) |\n",
            BlockFormatter(),
        )
        assert "**Hi**" in text
        assert "| A | B |" in text
        assert "[x](https://example.com)" in text
        assert not any(b.get("type") == "table" for b in rich)

    def test_fenced_tables_are_preserved_in_markdown(self) -> None:
        content = "Example:\n\n```\n| Col | Val |\n| --- | --- |\n| a | 1 |\n```\n"
        text, rich = _stream_markdown_and_rich_blocks(content, BlockFormatter())
        assert "| Col | Val |" in text
        assert "```" in text
        assert rich == []
