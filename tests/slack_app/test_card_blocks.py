"""Tests for native Slack card posting."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from slack_app.formatters.block_formatter import BlockFormatter
from src.tools.card_tool import build_slack_card_block


def _make_slack_client() -> MagicMock:
    client = MagicMock()
    client.chat_postMessage = MagicMock(return_value={"ts": "1234.0000", "ok": True})
    return client


def _make_message_service(slack_client: MagicMock):
    from slack_app.services.message_service import SlackMessageService

    svc = SlackMessageService(client=slack_client)
    svc._http_client = MagicMock()
    return svc


def _sample_block() -> dict:
    block = build_slack_card_block(
        title="PR ready",
        body="Opened a pull request.",
        buttons=[{"text": "Open PR", "url": "https://github.com/org/repo/pull/1"}],
    )
    assert block is not None
    return block


class TestSendCardBlock:
    def test_posts_card_block(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        block = _sample_block()
        ts = svc.send_card_block("C123", "1111.0000", block, title="PR ready")
        assert ts == "1234.0000"
        kwargs = client.chat_postMessage.call_args.kwargs
        assert kwargs["channel"] == "C123"
        assert kwargs["thread_ts"] == "1111.0000"
        assert kwargs["text"] == "PR ready"
        assert kwargs["blocks"][0]["type"] == "card"

    def test_hydrates_confirm_metadata(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        block = build_slack_card_block(
            title="Proceed?",
            buttons=[{"text": "Confirm", "action": "orchestrator_confirm"}],
        )
        assert block is not None
        ts = svc.send_card_block("C123", "1111.0000", block, title="Proceed?")
        assert ts == "1234.0000"
        button = client.chat_postMessage.call_args.kwargs["blocks"][0]["actions"][0]
        assert button["action_id"] == "orchestrator_confirm"
        assert "C123" in button["value"]
        assert "1111.0000" in button["value"]

    def test_refuses_non_card_payload(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        ts = svc.send_card_block(
            "C123",
            "1111.0000",
            {"type": "section", "text": {"type": "mrkdwn", "text": "nope"}},
        )
        assert ts is None
        client.chat_postMessage.assert_not_called()

    def test_returns_none_on_api_error(self) -> None:
        client = _make_slack_client()
        client.chat_postMessage.side_effect = RuntimeError("invalid_blocks")
        svc = _make_message_service(client)
        ts = svc.send_card_block("C123", "1111.0000", _sample_block())
        assert ts is None


class TestChunkCard:
    def test_card_block_gets_own_message(self) -> None:
        formatter = BlockFormatter()
        section = {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "hello"},
        }
        card = _sample_block()
        chunks = formatter.chunk_blocks([section, card, section])
        assert chunks == [[section], [card], [section]]
