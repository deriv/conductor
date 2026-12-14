"""Tests for fetch_slack_thread — mention resolution, cache behaviour, and API fallback."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from slack_sdk.errors import SlackApiError

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import src.tools.slack_thread_tool as _mod
from src.tools.slack_thread_tool import (
    _resolve_channel_name,
    _resolve_user,
    fetch_slack_thread,
    resolve_slack_mentions,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_client(display_name: str = "erin") -> MagicMock:
    """Return a mock WebClient whose users_info returns *display_name*."""
    client = MagicMock()
    client.users_info.return_value = {
        "user": {
            "name": display_name,
            "profile": {
                "display_name": display_name,
                "real_name": display_name,
            },
        }
    }
    return client


def _make_slack_api_error() -> SlackApiError:
    response = MagicMock()
    response.__getitem__ = MagicMock(return_value="user_not_found")
    return SlackApiError("user_not_found", response)


# ---------------------------------------------------------------------------
# 1. Mention format: @name (<@UID>) — display name AND Slack ID preserved
# ---------------------------------------------------------------------------


def test_resolve_mentions_returns_name_and_id():
    """<@UABC123> must expand to '@erin (<@UABC123>)' — name + Slack ID."""
    with patch.dict(_mod._user_cache, {"UABC123": "erin"}, clear=False):
        client = MagicMock()  # should not be called — UID already cached
        result = resolve_slack_mentions("<@UABC123> please review this", client)

    assert result == "@erin (<@UABC123>) please review this"
    assert "erin" in result
    assert "<@UABC123>" in result
    client.users_info.assert_not_called()


def test_resolve_mentions_handles_labelled_token():
    """<@UABC|display name> must expand to the same '@name (<@UID>)' format."""
    with patch.dict(_mod._user_cache, {"UABC123": "erin"}, clear=False):
        client = MagicMock()
        result = resolve_slack_mentions(
            "<@UABC123|display name> please review this", client
        )

    assert result == "@erin (<@UABC123>) please review this"
    client.users_info.assert_not_called()


# ---------------------------------------------------------------------------
# 2. Cache persists across calls — users.info called only once per UID
# ---------------------------------------------------------------------------


def test_user_cache_persists_across_calls():
    """_resolve_user must call users.info only once for the same UID."""
    uid = "UCACHE_TEST_001"
    client = _make_client("alice")

    # Clear any pre-existing entry for this UID
    _mod._user_cache.pop(uid, None)

    name1 = _resolve_user(client, uid)
    name2 = _resolve_user(client, uid)

    assert name1 == "alice"
    assert name2 == "alice"
    # Second call must be served from cache — API called exactly once
    client.users_info.assert_called_once_with(user=uid)

    # Cleanup
    _mod._user_cache.pop(uid, None)


# ---------------------------------------------------------------------------
# 3. API failure fallback must NOT leak the raw UID
# ---------------------------------------------------------------------------


def test_resolve_user_falls_back_to_unknown_on_api_error():
    """When users.info raises SlackApiError, the name must be 'unknown', not the UID."""
    uid = "UERROR_TEST_001"
    client = MagicMock()
    client.users_info.side_effect = _make_slack_api_error()

    # Clear any pre-existing entry
    _mod._user_cache.pop(uid, None)

    name = _resolve_user(client, uid)

    assert name == "unknown", f"Expected 'unknown', got {name!r}"
    assert name != uid, "Raw Slack UID must not be returned as the display name"

    # Cleanup
    _mod._user_cache.pop(uid, None)


# ---------------------------------------------------------------------------
# 4. Cache eviction: cache is cleared when it reaches _USER_CACHE_MAX_SIZE
# ---------------------------------------------------------------------------


def test_cache_is_cleared_when_full():
    """When the cache is at capacity, adding a new entry clears it first."""
    uid = "UEVICT_TEST_001"
    client = _make_client("evict_user")

    # Fill the cache to the limit with dummy entries
    _mod._user_cache.clear()
    for i in range(_mod._USER_CACHE_MAX_SIZE):
        _mod._user_cache[f"UFILL{i:04d}"] = f"user{i}"

    assert len(_mod._user_cache) == _mod._USER_CACHE_MAX_SIZE

    # Resolving a new UID should trigger a clear then insert
    _mod._user_cache.pop(uid, None)
    name = _resolve_user(client, uid)

    assert name == "evict_user"
    # Cache should now contain only the newly inserted entry (post-clear)
    assert len(_mod._user_cache) < _mod._USER_CACHE_MAX_SIZE

    # Cleanup
    _mod._user_cache.clear()


# ---------------------------------------------------------------------------
# 5. _resolve_channel_name — same cache/fallback contract as _resolve_user
# ---------------------------------------------------------------------------


def test_resolve_channel_name_caches_and_falls_back_on_error():
    """conversations.info is called once per channel; API errors fall back to the raw id."""
    channel_id = "CCACHE_TEST_001"
    client = MagicMock()
    client.conversations_info.return_value = {
        "channel": {"name": "conductor-bughunt-test1"}
    }
    _mod._channel_cache.pop(channel_id, None)

    name1 = _resolve_channel_name(client, channel_id)
    name2 = _resolve_channel_name(client, channel_id)

    assert name1 == "conductor-bughunt-test1"
    assert name2 == "conductor-bughunt-test1"
    client.conversations_info.assert_called_once_with(channel=channel_id)

    error_channel_id = "CERROR_TEST_001"
    error_client = MagicMock()
    error_client.conversations_info.side_effect = _make_slack_api_error()
    _mod._channel_cache.pop(error_channel_id, None)

    fallback_name = _resolve_channel_name(error_client, error_channel_id)
    assert fallback_name == error_channel_id, (
        "API failure must fall back to the raw channel id"
    )

    # Cleanup
    _mod._channel_cache.pop(channel_id, None)
    _mod._channel_cache.pop(error_channel_id, None)


# ---------------------------------------------------------------------------
# 6. fetch_slack_thread — locator validation and ID-based fetch
# ---------------------------------------------------------------------------


def test_fetch_slack_thread_rejects_neither_form() -> None:
    with patch.object(_mod.settings, "SLACK_BOT_TOKEN", "xoxb-test"):
        with pytest.raises(ValueError, match="not both, not neither"):
            fetch_slack_thread()


def test_fetch_slack_thread_rejects_both_forms() -> None:
    with patch.object(_mod.settings, "SLACK_BOT_TOKEN", "xoxb-test"):
        with pytest.raises(ValueError, match="not both, not neither"):
            fetch_slack_thread(
                slack_url="https://example.slack.com/archives/C012/p1234567890123456",
                channel_id="C012",
                thread_ts="1234567890.000100",
            )


def test_fetch_slack_thread_rejects_partial_ids() -> None:
    with patch.object(_mod.settings, "SLACK_BOT_TOKEN", "xoxb-test"):
        with pytest.raises(ValueError, match="must be provided together"):
            fetch_slack_thread(channel_id="C00000035")


def test_fetch_slack_thread_by_id_returns_conversation() -> None:
    client = MagicMock()
    client.conversations_replies.return_value = {
        "messages": [
            {"user": "UABC123", "text": "root message"},
            {"user": "UABC123", "text": "follow-up"},
        ]
    }
    with patch.object(_mod.settings, "SLACK_BOT_TOKEN", "xoxb-test"):
        with patch.object(_mod, "WebClient", return_value=client):
            with patch.dict(_mod._user_cache, {"UABC123": "erin"}, clear=False):
                result = fetch_slack_thread(
                    channel_id="c00000035",
                    thread_ts="1234567890.000100",
                )

    assert result["thread_url"] == ""
    assert result["channel_id"] == "C00000035"
    assert result["thread_ts"] == "1234567890.000100"
    assert result["message_count"] == 2
    assert "root message" in result["conversation"]
    client.conversations_replies.assert_called_once_with(
        channel="C00000035",
        ts="1234567890.000100",
    )


# ---------------------------------------------------------------------------
# 7. fetch_slack_thread — output bounded by settings, oldest dropped first
# ---------------------------------------------------------------------------


def _fetch_with_messages(messages: list[dict]) -> dict:
    client = MagicMock()
    client.conversations_replies.return_value = {"messages": messages}
    with (
        patch.object(_mod.settings, "SLACK_BOT_TOKEN", "xoxb-test"),
        patch.object(_mod, "WebClient", return_value=client),
        patch.dict(_mod._user_cache, {"UABC123": "erin"}, clear=False),
    ):
        return fetch_slack_thread(
            channel_id="C00000035",
            thread_ts="1234567890.000100",
        )


def test_fetch_slack_thread_drops_oldest_over_message_bound() -> None:
    max_messages = _mod.settings.SLACK_THREAD_CONTEXT_MAX_MESSAGES
    messages = [
        {"user": "UABC123", "text": f"message-{i}"} for i in range(max_messages + 5)
    ]

    result = _fetch_with_messages(messages)

    assert result["message_count"] == max_messages + 5  # total fetched
    # Oldest dropped, newest kept, omission notice present.  Match with a
    # trailing newline so "message-4" cannot collide with "message-49".
    assert "message-0\n" not in result["conversation"]
    assert "message-4\n" not in result["conversation"]
    assert "message-5\n" in result["conversation"]
    assert f"message-{max_messages + 4}" in result["conversation"]
    assert "earlier message(s) omitted" in result["conversation"]


def test_fetch_slack_thread_drops_oldest_over_char_bound() -> None:
    max_chars = _mod.settings.SLACK_THREAD_CONTEXT_MAX_CHARS
    messages = [
        {"user": "UABC123", "text": "x" * 2000} for _ in range((max_chars // 2000) + 3)
    ]

    result = _fetch_with_messages(messages)

    # Body stays near the bound (envelope + notice overhead allowed).
    assert len(result["conversation"]) < max_chars + 1000
    assert "earlier message(s) omitted" in result["conversation"]


def test_fetch_slack_thread_no_notice_when_within_bounds() -> None:
    messages = [
        {"user": "UABC123", "text": "root message"},
        {"user": "UABC123", "text": "follow-up"},
    ]

    result = _fetch_with_messages(messages)

    assert "omitted" not in result["conversation"]
    assert "root message" in result["conversation"]
    assert "follow-up" in result["conversation"]
