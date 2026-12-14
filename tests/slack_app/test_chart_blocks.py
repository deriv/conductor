"""Tests for native Slack data_visualization chart posting."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from slack_app.formatters.block_formatter import BlockFormatter
from src.tools.chart_tool import build_slack_data_visualization_block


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
    block = build_slack_data_visualization_block(
        chart_type="bar",
        title="Sales",
        x_labels=["A", "B"],
        y_values=[1.0, 2.0],
        y_axis_label="Count",
    )
    assert block is not None
    return block


class TestSendChartBlock:
    def test_posts_data_visualization_block(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        block = _sample_block()
        ts = svc.send_chart_block("C123", "1111.0000", block, title="Sales")
        assert ts == "1234.0000"
        kwargs = client.chat_postMessage.call_args.kwargs
        assert kwargs["channel"] == "C123"
        assert kwargs["thread_ts"] == "1111.0000"
        assert kwargs["text"] == "Sales"
        assert kwargs["blocks"] == [block]
        assert kwargs["blocks"][0]["type"] == "data_visualization"

    def test_refuses_non_chart_payload(self) -> None:
        client = _make_slack_client()
        svc = _make_message_service(client)
        ts = svc.send_chart_block(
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
        ts = svc.send_chart_block("C123", "1111.0000", _sample_block())
        assert ts is None


class TestChunkDataVisualization:
    def test_chart_block_gets_own_message(self) -> None:
        formatter = BlockFormatter()
        section = {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "hello"},
        }
        chart = _sample_block()
        chunks = formatter.chunk_blocks([section, chart, section])
        assert chunks == [[section], [chart], [section]]
