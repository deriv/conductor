"""Inbound Slack ``table`` blocks must reach the agent without crashing."""

from unittest.mock import MagicMock

import pytest

from slack_app.handlers.event_handler import SlackEventHandler, SurfaceType


@pytest.fixture
def handler():
    return SlackEventHandler(
        message_service=MagicMock(),
        status_service=MagicMock(),
        adk_client=MagicMock(),
        authorization_service=None,
        bot_user_id="UBOT",
        authorization_timeout=5.0,
    )


def _table(rows):
    return {"type": "table", "rows": rows}


def test_composer_table_on_event_blocks_is_extracted(handler) -> None:
    """A pasted table lives in event['blocks'], never in event['text']."""
    event = {
        "blocks": [
            _table(
                [
                    [
                        {"type": "raw_text", "text": "Env"},
                        {"type": "raw_text", "text": "Status"},
                    ],
                    [
                        {"type": "raw_text", "text": "qa"},
                        {"type": "raw_text", "text": "green"},
                    ],
                ]
            )
        ]
    }
    text = handler._extract_tables_from_event(event, [])
    assert "Env | Status" in text
    assert "qa | green" in text


def test_null_cell_does_not_raise(handler) -> None:
    """Slack sends JSON null for empty cells in user-pasted tables."""
    event = {
        "blocks": [
            _table(
                [
                    [
                        {"type": "raw_text", "text": "A"},
                        {"type": "raw_text", "text": "B"},
                    ],
                    [{"type": "raw_text", "text": "1"}, None],
                ]
            )
        ]
    }
    assert "1 |" in handler._extract_tables_from_event(event, [])


def test_raw_number_cell_keeps_its_value(handler) -> None:
    event = {
        "blocks": [
            _table(
                [
                    [{"type": "raw_text", "text": "count"}],
                    [{"type": "raw_number", "value": 42}],
                ]
            )
        ]
    }
    assert "42" in handler._extract_tables_from_event(event, [])


def test_attachment_tables_still_extracted(handler) -> None:
    """Shared/forwarded tables arrive under attachment['blocks']."""
    attachments = [{"blocks": [_table([[{"type": "raw_text", "text": "shared"}]])]}]
    assert "shared" in handler._extract_tables_from_event({}, attachments)


def test_table_only_mention_is_not_rejected_as_empty(handler) -> None:
    """Before the fix this returned the 'I didn't see a question' error."""
    request, error = handler._build_normalized_request(
        {
            "user": "U0000000063",
            "channel": "CCHANNEL",
            "ts": "111.111",
            "text": "<@UBOT>",
            "blocks": [
                _table(
                    [
                        [{"type": "raw_text", "text": "svc"}],
                        [{"type": "raw_text", "text": "order"}],
                    ]
                )
            ],
        },
        surface_type=SurfaceType.APP_MENTION,
    )
    assert error is None
    assert request is not None
    assert "[Table Data]:" in request.normalized_query
    assert "order" in request.normalized_query
