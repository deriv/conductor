"""Tests for the bughunt_* channel auto-join listener."""

from unittest.mock import MagicMock

from slack_app.listeners.events.channel_created import handle_channel_created
from src.config.settings import settings


def _event(channel_id: str, channel_name: str) -> dict:
    return {"channel": {"id": channel_id, "name": channel_name}}


def test_joins_channel_matching_autojoin_prefix(monkeypatch):
    monkeypatch.setattr(settings, "SLACK_AUTOJOIN_ENABLED", True)
    monkeypatch.setattr(settings, "SLACK_AUTOJOIN_CHANNEL_PREFIX", "bughunt_")
    client = MagicMock()

    handle_channel_created(client, _event("C123", "bughunt_2026_07"))

    client.conversations_join.assert_called_once_with(channel="C123")


def test_does_not_join_non_matching_channel(monkeypatch):
    monkeypatch.setattr(settings, "SLACK_AUTOJOIN_ENABLED", True)
    monkeypatch.setattr(settings, "SLACK_AUTOJOIN_CHANNEL_PREFIX", "bughunt_")
    client = MagicMock()

    handle_channel_created(client, _event("C456", "random-team-channel"))

    client.conversations_join.assert_not_called()


def test_skips_when_autojoin_disabled(monkeypatch):
    monkeypatch.setattr(settings, "SLACK_AUTOJOIN_ENABLED", False)
    monkeypatch.setattr(settings, "SLACK_AUTOJOIN_CHANNEL_PREFIX", "bughunt_")
    client = MagicMock()

    handle_channel_created(client, _event("C789", "bughunt_2026_07"))

    client.conversations_join.assert_not_called()


def test_logs_and_swallows_slack_api_errors(monkeypatch):
    monkeypatch.setattr(settings, "SLACK_AUTOJOIN_ENABLED", True)
    monkeypatch.setattr(settings, "SLACK_AUTOJOIN_CHANNEL_PREFIX", "bughunt_")
    client = MagicMock()
    client.conversations_join.side_effect = RuntimeError("boom")

    handle_channel_created(client, _event("C999", "bughunt_broken"))

    client.conversations_join.assert_called_once_with(channel="C999")
