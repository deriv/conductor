"""Tests for proactive Slack message classification."""

from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from src.slack_proactive.classify import (
    ProactiveAction,
    ProactiveClassifySchema,
    _from_schema,
    _ignore_result,
    classify_slack_message,
    proactive_classify_from_api_payload,
)


class TestProactiveClassifySchema:
    def test_valid_suggest(self) -> None:
        schema = ProactiveClassifySchema(
            action=ProactiveAction.suggest,
            confidence=0.85,
            summary="DB question",
            user_visible_one_liner="Try security_reviewer.",
        )
        assert schema.action == ProactiveAction.suggest
        assert schema.confidence == pytest.approx(0.85)

    def test_ignore_clears_one_liner_in_result(self) -> None:
        schema = ProactiveClassifySchema(
            action=ProactiveAction.ignore,
            confidence=0.99,
            summary="chit chat",
            user_visible_one_liner="should drop",
        )
        result = _from_schema(schema)
        assert result.user_visible_one_liner == ""

    def test_confidence_out_of_range_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ProactiveClassifySchema(
                action=ProactiveAction.reply,
                confidence=1.5,
                summary="x",
            )


class TestProactiveClassifyFromApiPayload:
    def test_valid_dict(self) -> None:
        result = proactive_classify_from_api_payload(
            {
                "action": "reply",
                "confidence": 0.95,
                "summary": "migration",
                "user_visible_one_liner": "Help",
            }
        )
        assert result.action == "reply"
        assert result.confidence == pytest.approx(0.95)

    def test_invalid_payload_defaults_ignore(self) -> None:
        result = proactive_classify_from_api_payload(
            {"action": "maybe", "confidence": 0.8}
        )
        assert result == _ignore_result()


class TestClassifySlackMessage:
    @patch("src.slack_proactive.classify._classify_with_instructor")
    def test_delegates_to_instructor(self, mock_classify: MagicMock) -> None:
        expected = _from_schema(
            ProactiveClassifySchema(
                action=ProactiveAction.suggest,
                confidence=0.9,
                summary="s",
                user_visible_one_liner="tip",
            )
        )
        mock_classify.return_value = expected

        result = classify_slack_message("How do I migrate?", is_thread_reply=True)

        mock_classify.assert_called_once()
        user_content = mock_classify.call_args.kwargs["user_content"]
        assert "reply inside an existing thread" in user_content
        assert "How do I migrate?" in user_content
        assert result == expected
