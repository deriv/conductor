"""Tests for Slack-native card payloads from generate_and_send_card."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.tools.card_tool import (
    build_slack_card_block,
    generate_and_send_card,
    hydrate_card_actions,
    is_valid_card_block,
)


def _result_card(**overrides):
    kwargs = {
        "title": "PR ready",
        "body": "Opened a pull request for the failing test.",
        "buttons": [
            {
                "text": "Open PR",
                "url": "https://github.com/org/repo/pull/1",
                "style": "primary",
            }
        ],
    }
    kwargs.update(overrides)
    return build_slack_card_block(**kwargs)


class TestBuildSlackCardBlock:
    def test_url_button_payload(self) -> None:
        block = _result_card()
        assert block is not None
        assert block["type"] == "card"
        assert block["title"]["text"] == "PR ready"
        assert block["body"]["text"].startswith("Opened a pull request")
        button = block["actions"][0]
        assert button["type"] == "button"
        assert button["url"].startswith("https://github.com/")
        assert button["style"] == "primary"
        assert "action_id" not in button

    def test_clips_overlong_fields(self) -> None:
        block = build_slack_card_block(title="T" * 200, body="B" * 400)
        assert block is not None
        assert len(block["title"]["text"]) == 150
        assert len(block["body"]["text"]) == 200

    def test_rejects_empty_card(self) -> None:
        assert build_slack_card_block() is None

    def test_rejects_only_invalid_buttons(self) -> None:
        assert (
            build_slack_card_block(buttons=[{"text": "Regen", "action": "regenerate"}])
            is None
        )

    def test_rejects_private_image_url(self) -> None:
        block = build_slack_card_block(
            title="Hi",
            hero_image_url="http://localhost/secret.png",
        )
        assert block is not None
        assert "hero_image" not in block

    def test_drops_unknown_action(self) -> None:
        block = build_slack_card_block(
            title="Nope",
            buttons=[{"text": "Regen", "action": "regenerate"}],
        )
        assert block is not None
        assert "actions" not in block

    def test_drops_stop_agent(self) -> None:
        block = build_slack_card_block(
            title="Running",
            buttons=[{"text": "Stop", "action": "stop_agent"}],
        )
        assert block is not None
        assert "actions" not in block

    def test_access_request_value_is_json(self) -> None:
        block = build_slack_card_block(
            title="Access request",
            buttons=[
                {
                    "text": "Approve",
                    "action": "access_request_approve",
                    "value": "req-123",
                }
            ],
        )
        assert block is not None
        value = json.loads(block["actions"][0]["value"])
        assert value == {"request_id": "req-123"}
        assert block["actions"][0]["style"] == "primary"

    def test_danger_action_gets_confirm(self) -> None:
        block = build_slack_card_block(
            title="Deny?",
            buttons=[
                {
                    "text": "Deny",
                    "action": "access_request_deny",
                    "value": "req-123",
                }
            ],
        )
        assert block is not None
        button = block["actions"][0]
        assert button["action_id"] == "access_request_deny"
        assert button["style"] == "danger"
        assert "confirm" in button

    def test_stop_cron_without_job_id_is_dropped(self) -> None:
        block = build_slack_card_block(
            title="Cron",
            buttons=[{"text": "Stop job", "action": "stop_cron_job"}],
        )
        assert block is not None
        assert "actions" not in block

    def test_caps_buttons_at_three(self) -> None:
        buttons = [
            {"text": f"Open {i}", "url": f"https://example.com/{i}"} for i in range(5)
        ]
        block = build_slack_card_block(title="Many", buttons=buttons)
        assert block is not None
        assert len(block["actions"]) == 3


class TestHydrateAndValidate:
    def test_hydrates_confirm_metadata(self) -> None:
        block = build_slack_card_block(
            title="Proceed?",
            buttons=[{"text": "Confirm", "action": "orchestrator_confirm"}],
        )
        assert block is not None
        hydrated = hydrate_card_actions(
            dict(block), channel_id="C123", thread_ts="1111.0000"
        )
        meta = json.loads(hydrated["actions"][0]["value"])
        assert meta["channel_id"] == "C123"
        assert meta["thread_ts"] == "1111.0000"
        assert meta["decision"] == "confirm"

    def test_is_valid_rejects_unknown_action_id(self) -> None:
        assert not is_valid_card_block(
            {
                "type": "card",
                "title": {"type": "mrkdwn", "text": "x"},
                "actions": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "x"},
                        "action_id": "not_a_real_action",
                    }
                ],
            }
        )


class TestGenerateAndSendCard:
    def test_returns_pending_block(self) -> None:
        result = generate_and_send_card(
            title="PR ready",
            body="Opened a pull request.",
            buttons=[{"text": "Open PR", "url": "https://github.com/org/repo/pull/1"}],
        )
        assert result["_pending_card_block"]["type"] == "card"
        assert "native card" in result["result"]
        assert result["_pending_card_title"] == "PR ready"

    def test_invalid_returns_error(self) -> None:
        result = generate_and_send_card()
        assert "_pending_card_block" not in result
        assert result["result"].startswith("Error:")
