"""Tests for the shared Slack toolkit.

Every tool is tested against a mocked WebClient — no real Slack access.
Covers the membership-check failure path for the write tools, the
scheduled-message validation window, file content/metadata branching, and the
manifest guard against forbidden scopes.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from slack_sdk.errors import SlackApiError

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import src.tools.slack_toolkit as _mod
from src.config.settings import settings
from src.tools import slack_thread_tool

_REPO_ROOT = Path(__file__).resolve().parents[3]

# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


def _slack_error(code: str) -> SlackApiError:
    response = MagicMock()
    response.get = MagicMock(return_value=code)
    response.__getitem__ = MagicMock(return_value=code)
    return SlackApiError(code, response)


def _member_channel(**overrides) -> dict:
    channel = {"id": "C123", "name": "eng-updates", "is_member": True}
    channel.update(overrides)
    return channel


@pytest.fixture
def client(monkeypatch):
    """Patch WebClient + token so every tool call hits a MagicMock."""
    mock_client = MagicMock()
    monkeypatch.setattr(_mod, "WebClient", MagicMock(return_value=mock_client))
    monkeypatch.setattr(settings, "SLACK_BOT_TOKEN", "xoxb-test-token")
    # Name caches are shared with slack_thread_tool — keep tests hermetic.
    slack_thread_tool._user_cache.clear()
    slack_thread_tool._channel_cache.clear()
    yield mock_client
    slack_thread_tool._user_cache.clear()
    slack_thread_tool._channel_cache.clear()


# ---------------------------------------------------------------------------
# Token guard
# ---------------------------------------------------------------------------


def test_missing_token_raises(monkeypatch):
    monkeypatch.setattr(settings, "SLACK_BOT_TOKEN", "")
    with pytest.raises(ValueError, match="SLACK_BOT_TOKEN"):
        _mod.slack_search_channels("eng")


# ---------------------------------------------------------------------------
# slack_search_channels
# ---------------------------------------------------------------------------


def test_search_channels_matches_name_and_topic(client):
    client.users_conversations.return_value = {
        "channels": [
            {
                "id": "C1",
                "name": "eng-updates",
                "topic": {"value": ""},
                "purpose": {"value": ""},
            },
            {
                "id": "C2",
                "name": "random",
                "topic": {"value": "engineering chat"},
                "purpose": {"value": ""},
            },
            {
                "id": "C3",
                "name": "marketing",
                "topic": {"value": ""},
                "purpose": {"value": ""},
            },
        ],
        "response_metadata": {"next_cursor": ""},
    }

    result = _mod.slack_search_channels("#eng")

    assert result["match_count"] == 2
    assert result["channel_ids"] == ["C1", "C2"]
    assert result["searched_count"] == 3
    assert result["truncated"] is False
    assert "[UNTRUSTED" in result["matches"]
    # Phase 1: public channels only
    assert client.users_conversations.call_args.kwargs["types"] == "public_channel"


def test_search_channels_is_membership_scoped(client):
    """Search uses users.conversations (bot's channels), never the whole workspace.

    conversations.list does not reliably honour ``limit`` — it has been seen
    returning ~10-20 per page — so listing the whole workspace silently
    truncated at the page cap and made real channels look nonexistent.
    """
    client.users_conversations.return_value = {
        "channels": [],
        "response_metadata": {"next_cursor": ""},
    }

    _mod.slack_search_channels("eng")

    assert client.users_conversations.called
    assert not client.conversations_list.called


def test_search_channels_includes_private_when_extended_scopes_enabled(
    client, monkeypatch
):
    monkeypatch.setattr(settings, "SLACK_EXTENDED_SCOPES_ENABLED", True)
    client.users_conversations.return_value = {"channels": []}

    _mod.slack_search_channels("eng")

    assert "private_channel" in client.users_conversations.call_args.kwargs["types"]


def test_search_channels_paginates(client):
    client.users_conversations.side_effect = [
        {
            "channels": [
                {
                    "id": "C1",
                    "name": "eng-a",
                    "topic": {"value": ""},
                    "purpose": {"value": ""},
                }
            ],
            "response_metadata": {"next_cursor": "cursor-2"},
        },
        {
            "channels": [
                {
                    "id": "C2",
                    "name": "eng-b",
                    "topic": {"value": ""},
                    "purpose": {"value": ""},
                }
            ],
            "response_metadata": {"next_cursor": ""},
        },
    ]

    result = _mod.slack_search_channels("eng")

    assert result["channel_ids"] == ["C1", "C2"]
    assert result["truncated"] is False
    assert client.users_conversations.call_count == 2
    assert client.users_conversations.call_args.kwargs["cursor"] == "cursor-2"


def test_search_channels_reports_truncation_at_page_cap(client, monkeypatch):
    """Hitting the page cap must surface truncated=True, not a silent short list."""
    monkeypatch.setattr(_mod, "_MAX_PAGES", 2)
    client.users_conversations.return_value = {
        "channels": [
            {
                "id": "C1",
                "name": "eng-a",
                "topic": {"value": ""},
                "purpose": {"value": ""},
            }
        ],
        # Cursor never exhausts, so the cap is what stops us.
        "response_metadata": {"next_cursor": "more"},
    }

    result = _mod.slack_search_channels("eng")

    assert result["truncated"] is True
    assert client.users_conversations.call_count == 2


# ---------------------------------------------------------------------------
# slack_list_my_channels
# ---------------------------------------------------------------------------


def test_list_my_channels_returns_sorted_membership(client):
    client.users_conversations.return_value = {
        "channels": [
            {
                "id": "C2",
                "name": "zeta",
                "topic": {"value": ""},
                "purpose": {"value": ""},
            },
            {
                "id": "C1",
                "name": "alpha",
                "topic": {"value": "first"},
                "purpose": {"value": ""},
            },
        ],
        "response_metadata": {"next_cursor": ""},
    }

    result = _mod.slack_list_my_channels()

    assert result["channel_count"] == 2
    assert result["channel_ids"] == ["C1", "C2"]  # sorted by name
    assert result["truncated"] is False
    assert "[UNTRUSTED" in result["channels"]
    assert "#alpha" in result["channels"]


def test_list_my_channels_handles_empty_membership(client):
    client.users_conversations.return_value = {
        "channels": [],
        "response_metadata": {"next_cursor": ""},
    }

    result = _mod.slack_list_my_channels()

    assert result["channel_count"] == 0
    assert result["channel_ids"] == []
    assert "not in any channel" in result["channels"]


# ---------------------------------------------------------------------------
# slack_search_users
# ---------------------------------------------------------------------------


def test_search_users_matches_email_and_skips_bots_and_deleted(client):
    client.users_list.return_value = {
        "members": [
            {
                "id": "U1",
                "name": "alice",
                "deleted": False,
                "is_bot": False,
                "profile": {
                    "display_name": "alice",
                    "real_name": "Sample User",
                    "email": "alice@your-domain.com",
                },
            },
            {
                "id": "U2",
                "name": "botuser",
                "deleted": False,
                "is_bot": True,
                "profile": {"display_name": "alice-bot", "real_name": "", "email": ""},
            },
            {
                "id": "U3",
                "name": "gone",
                "deleted": True,
                "is_bot": False,
                "profile": {"display_name": "alice-old", "real_name": "", "email": ""},
            },
        ],
    }

    result = _mod.slack_search_users("alice@your-domain.com")

    assert result["user_ids"] == ["U1"]
    assert result["match_count"] == 1
    assert "[UNTRUSTED" in result["matches"]


# ---------------------------------------------------------------------------
# slack_read_user_profile
# ---------------------------------------------------------------------------


def test_read_user_profile_returns_wrapped_fields(client):
    client.users_info.return_value = {
        "user": {
            "name": "alice",
            "tz": "Etc/UTC",
            "is_admin": True,
            "is_bot": False,
            "deleted": False,
            "profile": {
                "display_name": "alice",
                "real_name": "Sample User",
                "email": "alice@your-domain.com",
                "title": "Engineer",
                "status_text": "",
            },
        }
    }

    result = _mod.slack_read_user_profile("U1")

    assert result["user_id"] == "U1"
    assert "alice@your-domain.com" in result["profile"]
    assert "[UNTRUSTED" in result["profile"]


# ---------------------------------------------------------------------------
# slack_list_channel_members
# ---------------------------------------------------------------------------


def test_list_channel_members_resolves_names(client):
    client.conversations_members.return_value = {"members": ["U1", "U2"]}
    client.users_info.return_value = {
        "user": {
            "name": "someone",
            "profile": {"display_name": "someone", "real_name": "Sample User"},
        }
    }
    client.conversations_info.return_value = {"channel": _member_channel()}

    result = _mod.slack_list_channel_members("C123")

    assert result["member_count"] == 2
    assert "U1 | someone" in result["members"]
    assert result["channel_name"] == "eng-updates"


def test_list_channel_members_not_found_raises_invite_error(client):
    client.conversations_members.side_effect = _slack_error("channel_not_found")

    with pytest.raises(RuntimeError, match="workspace admin must invite"):
        _mod.slack_list_channel_members("C404")


# ---------------------------------------------------------------------------
# slack_read_file
# ---------------------------------------------------------------------------


def test_read_file_downloads_text_content(client, monkeypatch):
    client.files_info.return_value = {
        "file": {
            "name": "notes.txt",
            "mimetype": "text/plain",
            "size": 11,
            "url_private_download": "https://files.slack.com/notes.txt",
        },
    }
    http_response = MagicMock(content=b"hello world")
    monkeypatch.setattr(_mod.httpx, "get", MagicMock(return_value=http_response))

    result = _mod.slack_read_file("F1")

    assert result["truncated"] is False
    assert "hello world" in result["content"]
    assert "[UNTRUSTED" in result["content"]
    # Download must carry the bot token as a Bearer credential.
    headers = _mod.httpx.get.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer xoxb-test-token"


def test_read_file_binary_returns_metadata_only(client, monkeypatch):
    client.files_info.return_value = {
        "file": {
            "name": "pic.png",
            "mimetype": "image/png",
            "size": 12345,
            "permalink": "https://slack.com/pic",
            "url_private": "https://files.slack.com/pic.png",
        },
    }
    fake_get = MagicMock()
    monkeypatch.setattr(_mod.httpx, "get", fake_get)

    result = _mod.slack_read_file("F2")

    assert "binary file" in result["content"]
    fake_get.assert_not_called()


def test_read_file_truncates_oversize_content(client, monkeypatch):
    client.files_info.return_value = {
        "file": {
            "name": "big.log",
            "mimetype": "text/plain",
            "size": 999999,
            "url_private_download": "https://files.slack.com/big.log",
        },
    }
    http_response = MagicMock(content=b"x" * (_mod._MAX_FILE_BYTES + 500))
    monkeypatch.setattr(_mod.httpx, "get", MagicMock(return_value=http_response))

    result = _mod.slack_read_file("F3")

    assert result["truncated"] is True


# ---------------------------------------------------------------------------
# slack_describe_image
# ---------------------------------------------------------------------------


def test_describe_image_uses_vision_helper(client, monkeypatch):
    client.files_info.return_value = {
        "file": {
            "id": "FIMG1",
            "name": "screenshot.png",
            "mimetype": "image/png",
            "size": 12345,
            "url_private_download": "https://files.slack.com/screenshot.png",
        },
    }

    from bughunt_agent.tools import slack_dump

    fake_describe = MagicMock(return_value="The screenshot shows a TestMu dashboard.")
    monkeypatch.setattr(slack_dump, "describe_image", fake_describe)

    result = _mod.slack_describe_image("FIMG1", context_text="TestMu setup")

    assert result["file_id"] == "FIMG1"
    assert result["mimetype"] == "image/png"
    assert "TestMu dashboard" in result["description"]
    assert "[UNTRUSTED" in result["description"]
    fake_describe.assert_called_once_with(
        client.files_info.return_value["file"],
        "xoxb-test-token",
        message_text="TestMu setup",
    )


def test_describe_image_rejects_non_image_without_vision_call(client, monkeypatch):
    client.files_info.return_value = {
        "file": {
            "id": "FTXT1",
            "name": "notes.txt",
            "mimetype": "text/plain",
            "size": 123,
        },
    }

    result = _mod.slack_describe_image("FTXT1")

    assert "not an image" in result["description"]


# ---------------------------------------------------------------------------
# slack_read_channel
# ---------------------------------------------------------------------------


def test_read_channel_formats_history_chronologically(client):
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.conversations_history.return_value = {
        "messages": [  # Slack returns newest first
            {"user": "U1", "text": "second message", "ts": "2.0"},
            {"user": "U1", "text": "first message", "ts": "1.0", "reply_count": 3},
        ],
    }
    client.users_info.return_value = {
        "user": {
            "name": "alice",
            "profile": {"display_name": "alice", "real_name": "Sample User"},
        }
    }

    result = _mod.slack_read_channel("C123", days=3)

    assert result["message_count"] == 2
    conversation = result["conversation"]
    assert conversation.index("first message") < conversation.index("second message")
    assert "[Thread: 3 replies" in conversation
    assert "[UNTRUSTED" in conversation


def test_read_channel_requires_membership(client):
    client.conversations_info.return_value = {
        "channel": _member_channel(is_member=False)
    }

    with pytest.raises(RuntimeError, match="workspace admin must invite"):
        _mod.slack_read_channel("C123")
    client.conversations_history.assert_not_called()


# ---------------------------------------------------------------------------
# slack_send_message — membership check is the failure path that matters
# ---------------------------------------------------------------------------


def test_send_message_posts_when_member(client):
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_postMessage.return_value = {"ts": "123.456"}
    client.chat_getPermalink.return_value = {
        "permalink": "https://x.slack.com/archives/C123/p123456"
    }

    result = _mod.slack_send_message("C123", "hello", thread_ts="111.0")

    assert result == {
        "ok": True,
        "channel_id": "C123",
        "ts": "123.456",
        "permalink": "https://x.slack.com/archives/C123/p123456",
    }
    kwargs = client.chat_postMessage.call_args.kwargs
    assert kwargs == {
        "channel": "C123",
        "thread_ts": "111.0",
        "markdown_text": "hello",
    }
    client.chat_getPermalink.assert_called_once_with(
        channel="C123", message_ts="123.456"
    )


def test_send_message_coerces_numeric_thread_ts_to_string(client):
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_postMessage.return_value = {"ts": "123.456"}
    client.chat_getPermalink.return_value = {
        "permalink": "https://x.slack.com/archives/C123/p123456"
    }

    _mod.slack_send_message("C123", "hi", thread_ts=1787208907.416669)

    assert client.chat_postMessage.call_args.kwargs["thread_ts"] == (
        "1787208907.416669"
    )
    assert isinstance(client.chat_postMessage.call_args.kwargs["thread_ts"], str)


def test_send_message_strips_quoted_thread_ts(client):
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_postMessage.return_value = {"ts": "123.456"}
    client.chat_getPermalink.return_value = {
        "permalink": "https://x.slack.com/archives/C123/p123456"
    }

    _mod.slack_send_message("C123", "hi", thread_ts='"1787208907.416669"')

    assert client.chat_postMessage.call_args.kwargs["thread_ts"] == (
        "1787208907.416669"
    )


def test_send_message_posts_native_markdown_with_tables_and_links(client):
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_postMessage.return_value = {"ts": "1.0"}

    body = (
        "**Status:** done\n\n"
        "| Col | Link |\n"
        "| --- | --- |\n"
        "| a | [docs](https://example.com) |\n"
    )
    _mod.slack_send_message("C123", body)

    kwargs = client.chat_postMessage.call_args.kwargs
    assert "blocks" not in kwargs
    assert "text" not in kwargs
    assert kwargs["markdown_text"] == body
    assert "[docs](https://example.com)" in kwargs["markdown_text"]


def test_send_message_chunks_oversized_markdown(client):
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_postMessage.return_value = {"ts": "1.0"}

    # Force two markdown_text posts when over the ~11k limit.
    body = ("para\n\n" * 2000) + "tail"
    assert len(body) > _mod._MAX_MARKDOWN_TEXT_LEN

    _mod.slack_send_message("C123", body)

    assert client.chat_postMessage.call_count >= 2
    first = client.chat_postMessage.call_args_list[0].kwargs["markdown_text"]
    assert len(first) <= _mod._MAX_MARKDOWN_TEXT_LEN


def test_send_message_permalink_failure_does_not_fail_post(client):
    """A ``chat.getPermalink`` error is best-effort — the post must still succeed."""
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_postMessage.return_value = {"ts": "123.456"}
    client.chat_getPermalink.side_effect = _slack_error("permalink_lookup_failed")

    result = _mod.slack_send_message("C123", "hello")

    assert result == {
        "ok": True,
        "channel_id": "C123",
        "ts": "123.456",
        "permalink": "",
    }


def test_send_message_blocked_when_not_member(client):
    client.conversations_info.return_value = {
        "channel": _member_channel(is_member=False)
    }

    with pytest.raises(RuntimeError, match="workspace admin must invite"):
        _mod.slack_send_message("C123", "hello")
    client.chat_postMessage.assert_not_called()


def test_send_message_blocked_when_channel_not_found(client):
    client.conversations_info.side_effect = _slack_error("channel_not_found")

    with pytest.raises(RuntimeError, match="workspace admin must invite"):
        _mod.slack_send_message("C404", "hello")
    client.chat_postMessage.assert_not_called()


def test_send_message_allows_dm_without_is_member_flag(client):
    client.conversations_info.return_value = {"channel": {"id": "D1", "is_im": True}}
    client.chat_postMessage.return_value = {"ts": "1.0"}

    result = _mod.slack_send_message("D1", "hello")

    assert result["ok"] is True


def test_send_message_uploads_screenshots(client, tmp_path, monkeypatch):
    shot = tmp_path / "bug.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(
        _mod,
        "is_path_within_allowed_dirs",
        lambda path, allowed, allow_system_temp=False: True,
    )
    monkeypatch.setattr(_mod, "is_sensitive_path", lambda path: False)

    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_postMessage.return_value = {"ts": "123.456"}
    client.files_upload_v2.return_value = {"ok": True}

    result = _mod.slack_send_message(
        "C123",
        "🔴 Bug — login broken\nhttps://github.com/o/r/issues/1",
        file_paths=[str(shot)],
    )

    assert result["ok"] is True
    assert result["ts"] == "123.456"
    assert result["files_uploaded"] == [str(shot)]
    assert "file_errors" not in result
    client.files_upload_v2.assert_called_once_with(
        channel="C123",
        file=str(shot),
        filename="bug.png",
        title="bug.png",
        thread_ts="123.456",
    )


def test_send_message_resolves_browser_media_url_path(client, tmp_path, monkeypatch):
    media_root = tmp_path / "browser-media"
    shot = media_root / "browser" / "shot.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(settings, "BROWSER_MEDIA_PATH", str(media_root))
    monkeypatch.setattr(_mod, "is_sensitive_path", lambda path: False)
    monkeypatch.setattr(
        _mod,
        "is_path_within_allowed_dirs",
        lambda path, allowed, allow_system_temp=False: False,
    )

    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_postMessage.return_value = {"ts": "55.1"}
    client.files_upload_v2.return_value = {"ok": True}

    result = _mod.slack_send_message(
        "C123",
        "bug",
        file_paths=["/browser-media/browser/shot.png?exp=1&sig=abc"],
    )

    assert result["ok"] is True
    assert result["files_uploaded"] == [str(shot.resolve())]
    client.files_upload_v2.assert_called_once()
    assert client.files_upload_v2.call_args.kwargs["file"] == str(shot.resolve())


def test_send_message_rejects_missing_screenshot(client, tmp_path, monkeypatch):
    monkeypatch.setattr(
        _mod,
        "is_path_within_allowed_dirs",
        lambda path, allowed, allow_system_temp=False: True,
    )
    monkeypatch.setattr(_mod, "is_sensitive_path", lambda path: False)
    client.conversations_info.return_value = {"channel": _member_channel()}

    with pytest.raises(ValueError, match="File not found"):
        _mod.slack_send_message(
            "C123", "bug", file_paths=[str(tmp_path / "missing.png")]
        )
    client.chat_postMessage.assert_not_called()
    client.files_upload_v2.assert_not_called()


def test_send_message_file_upload_error_is_reported(client, tmp_path, monkeypatch):
    shot = tmp_path / "bug.png"
    shot.write_bytes(b"png")
    monkeypatch.setattr(
        _mod,
        "is_path_within_allowed_dirs",
        lambda path, allowed, allow_system_temp=False: True,
    )
    monkeypatch.setattr(_mod, "is_sensitive_path", lambda path: False)
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_postMessage.return_value = {"ts": "9.9"}
    client.files_upload_v2.side_effect = _slack_error("file_uploads_disabled")

    result = _mod.slack_send_message("C123", "bug", file_paths=[str(shot)])

    assert result["ok"] is True
    assert result["files_uploaded"] == []
    assert result["file_errors"] == ["bug.png: file_uploads_disabled"]


def test_send_message_files_at_root_captions_lead_screenshot(
    client, tmp_path, monkeypatch
):
    """Bughunt-style root post: screenshot + summary as one combined message."""
    shot = tmp_path / "bug.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setattr(
        _mod,
        "is_path_within_allowed_dirs",
        lambda path, allowed, allow_system_temp=False: True,
    )
    monkeypatch.setattr(_mod, "is_sensitive_path", lambda path: False)
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.files_upload_v2.return_value = {
        "file": {"shares": {"public": {"C123": [{"ts": "200.1"}]}}}
    }
    client.chat_getPermalink.return_value = {
        "permalink": "https://x.slack.com/archives/C123/p2001"
    }

    result = _mod.slack_send_message(
        "C123",
        "🔴 P1-Urgent — login broken",
        file_paths=[str(shot)],
        files_at_root=True,
    )

    assert result == {
        "ok": True,
        "channel_id": "C123",
        "ts": "200.1",
        "permalink": "https://x.slack.com/archives/C123/p2001",
        "files_uploaded": [str(shot)],
    }
    client.chat_postMessage.assert_not_called()
    client.files_upload_v2.assert_called_once_with(
        channel="C123",
        file=str(shot),
        filename="bug.png",
        title="bug.png",
        initial_comment="🔴 P1-Urgent — login broken",
    )


def test_send_message_files_at_root_threads_extra_files(client, tmp_path, monkeypatch):
    lead = tmp_path / "lead.png"
    lead.write_bytes(b"lead")
    extra = tmp_path / "extra.png"
    extra.write_bytes(b"extra")
    monkeypatch.setattr(
        _mod,
        "is_path_within_allowed_dirs",
        lambda path, allowed, allow_system_temp=False: True,
    )
    monkeypatch.setattr(_mod, "is_sensitive_path", lambda path: False)
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.files_upload_v2.side_effect = [
        {"file": {"shares": {"public": {"C123": [{"ts": "200.1"}]}}}},
        {"ok": True},
    ]

    result = _mod.slack_send_message(
        "C123",
        "summary",
        file_paths=[str(lead), str(extra)],
        files_at_root=True,
    )

    assert result["ts"] == "200.1"
    assert result["files_uploaded"] == [str(lead), str(extra)]
    second_call_kwargs = client.files_upload_v2.call_args_list[1].kwargs
    assert second_call_kwargs["thread_ts"] == "200.1"


def test_send_message_files_at_root_ignored_when_threaded(
    client, tmp_path, monkeypatch
):
    """``files_at_root`` only applies to root posts, not thread replies."""
    shot = tmp_path / "bug.png"
    shot.write_bytes(b"png")
    monkeypatch.setattr(
        _mod,
        "is_path_within_allowed_dirs",
        lambda path, allowed, allow_system_temp=False: True,
    )
    monkeypatch.setattr(_mod, "is_sensitive_path", lambda path: False)
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_postMessage.return_value = {"ts": "9.9"}
    client.files_upload_v2.return_value = {"ok": True}

    result = _mod.slack_send_message(
        "C123",
        "detail reply",
        thread_ts="1.0",
        file_paths=[str(shot)],
        files_at_root=True,
    )

    client.chat_postMessage.assert_called_once_with(
        channel="C123",
        thread_ts="1.0",
        markdown_text="detail reply",
    )
    assert result["files_uploaded"] == [str(shot)]


# ---------------------------------------------------------------------------
# slack_schedule_message
# ---------------------------------------------------------------------------


def test_schedule_message_returns_scheduled_id(client):
    client.conversations_info.return_value = {"channel": _member_channel()}
    client.chat_scheduleMessage.return_value = {"scheduled_message_id": "Q123"}
    post_at = int(time.time()) + 3600

    result = _mod.slack_schedule_message("C123", "later", post_at)

    assert result["scheduled_message_id"] == "Q123"
    client.chat_scheduleMessage.assert_called_once()


def test_schedule_message_rejects_past_timestamp(client):
    with pytest.raises(ValueError, match="in the past"):
        _mod.slack_schedule_message("C123", "later", int(time.time()) - 10)
    client.chat_scheduleMessage.assert_not_called()


def test_schedule_message_rejects_beyond_120_days(client):
    post_at = int(time.time()) + 121 * 86_400
    with pytest.raises(ValueError, match="120 days"):
        _mod.slack_schedule_message("C123", "later", post_at)
    client.chat_scheduleMessage.assert_not_called()


def test_schedule_message_requires_membership(client):
    client.conversations_info.return_value = {
        "channel": _member_channel(is_member=False)
    }

    with pytest.raises(RuntimeError, match="workspace admin must invite"):
        _mod.slack_schedule_message("C123", "later", int(time.time()) + 3600)
    client.chat_scheduleMessage.assert_not_called()


# ---------------------------------------------------------------------------
# slack_add_reaction
# ---------------------------------------------------------------------------


def test_add_reaction_strips_colons(client):
    result = _mod.slack_add_reaction("C123", "1.0", ":thumbsup:")

    assert result["ok"] is True
    client.reactions_add.assert_called_once_with(
        channel="C123", timestamp="1.0", name="thumbsup"
    )


def test_add_reaction_already_reacted_is_ok(client):
    client.reactions_add.side_effect = _slack_error("already_reacted")

    result = _mod.slack_add_reaction("C123", "1.0", "eyes")

    assert result["ok"] is True
    assert result["already_reacted"] is True


# ---------------------------------------------------------------------------
# Phase 2 tools (mocked — no real scopes needed)
# ---------------------------------------------------------------------------


def test_get_reactions_formats_counts_and_users(client):
    client.reactions_get.return_value = {
        "message": {"reactions": [{"name": "eyes", "count": 2, "users": ["U1", "U2"]}]}
    }
    client.users_info.return_value = {
        "user": {
            "name": "someone",
            "profile": {"display_name": "someone", "real_name": ""},
        }
    }

    result = _mod.slack_get_reactions("C123", "1.0")

    assert result["reaction_count"] == 1
    assert ":eyes: x2" in result["reactions"]


def test_search_emojis_filters_custom_names(client):
    client.emoji_list.return_value = {
        "emoji": {"party-parrot": "url1", "partyblob": "url2", "sadblob": "url3"}
    }

    result = _mod.slack_search_emojis(":party:")

    assert result["emoji_names"] == ["party-parrot", "partyblob"]
    assert result["match_count"] == 2


def test_read_canvas_downloads_content(client, monkeypatch):
    client.files_info.return_value = {
        "file": {
            "title": "Runbook",
            "url_private_download": "https://files.slack.com/canvas",
        },
    }
    http_response = MagicMock(content=b"# Runbook\ncontent")
    monkeypatch.setattr(_mod.httpx, "get", MagicMock(return_value=http_response))

    result = _mod.slack_read_canvas("F9")

    assert result["title"] == "Runbook"
    assert "Runbook" in result["content"]
    assert "[UNTRUSTED" in result["content"]


def test_create_canvas_standalone_and_channel(client):
    client.canvases_create.return_value = {"canvas_id": "F10"}
    result = _mod.slack_create_canvas("Title", "# body")
    assert result["canvas_id"] == "F10"
    client.canvases_create.assert_called_once()

    client.conversations_info.return_value = {"channel": _member_channel()}
    client.conversations_canvases_create.return_value = {"canvas_id": "F11"}
    result = _mod.slack_create_canvas("Title", "# body", channel_id="C123")
    assert result["canvas_id"] == "F11"
    client.conversations_canvases_create.assert_called_once()


def test_update_canvas_replaces_content(client):
    result = _mod.slack_update_canvas("F10", "# new body")

    assert result["ok"] is True
    changes = client.canvases_edit.call_args.kwargs["changes"]
    assert changes[0]["operation"] == "replace"
    assert changes[0]["document_content"]["markdown"] == "# new body"


# ---------------------------------------------------------------------------
# Registration groups + manifest guard
# ---------------------------------------------------------------------------


def test_phase1_and_phase2_tool_groups_are_disjoint_and_complete():
    phase1_names = {tool.__name__ for tool in _mod.PHASE1_TOOLS}
    phase2_names = {tool.__name__ for tool in _mod.PHASE2_TOOLS}

    # slack_search_channels is feature-flagged off by default
    # (SLACK_SEARCH_CHANNELS_ENABLED), so Phase 1 exposes 10 tools by default:
    # the 9 unflagged originals plus slack_list_my_channels.
    assert len(_mod.PHASE1_TOOLS) == 10
    assert "slack_search_channels" not in phase1_names
    assert "slack_describe_image" in phase1_names
    # Membership listing is never flagged off — it is how an agent discovers
    # what it can reach when search is unavailable.
    assert "slack_list_my_channels" in phase1_names
    assert len(_mod.PHASE2_TOOLS) == 5
    assert not phase1_names & phase2_names
    # Phase 2 tools need scopes the deployed app may lack — never in Phase 1.
    assert "slack_get_reactions" in phase2_names
    assert "slack_send_message" in phase1_names


def test_search_channels_gated_by_feature_flag(monkeypatch):
    """slack_search_channels is only registered when the flag is enabled."""
    import importlib

    monkeypatch.setattr(
        _mod.settings, "SLACK_SEARCH_CHANNELS_ENABLED", True, raising=False
    )
    reloaded = importlib.reload(_mod)
    try:
        phase1_names = {tool.__name__ for tool in reloaded.PHASE1_TOOLS}
        readonly_names = {tool.__name__ for tool in reloaded.PHASE1_READONLY_TOOLS}
        assert "slack_search_channels" in phase1_names
        assert "slack_search_channels" in readonly_names
        assert len(reloaded.PHASE1_TOOLS) == 11
    finally:
        # Restore the module to its default (flag-off) state for later tests.
        monkeypatch.setattr(
            reloaded.settings, "SLACK_SEARCH_CHANNELS_ENABLED", False, raising=False
        )
        importlib.reload(reloaded)


def test_manifest_never_grants_chat_write_public():
    """chat:write.public would let the bot post to ANY public channel,
    voiding slack_send_message's enforcement boundary (design.md D2)."""
    manifest = json.loads(
        (_REPO_ROOT / "slack_app" / "CONDUCTOR_APP_MANIFEST.json").read_text()
    )
    bot_scopes = manifest["oauth_config"]["scopes"]["bot"]

    assert "chat:write.public" not in bot_scopes


def test_manifest_contains_channels_manage():
    """Public conversations.create needs channels:manage."""
    manifest = json.loads(
        (_REPO_ROOT / "slack_app" / "CONDUCTOR_APP_MANIFEST.json").read_text()
    )
    bot_scopes = set(manifest["oauth_config"]["scopes"]["bot"])

    assert "channels:manage" in bot_scopes


def test_manifest_contains_phase2_scopes():
    manifest = json.loads(
        (_REPO_ROOT / "slack_app" / "CONDUCTOR_APP_MANIFEST.json").read_text()
    )
    bot_scopes = set(manifest["oauth_config"]["scopes"]["bot"])

    required = {
        "reactions:read",
        "canvases:read",
        "canvases:write",
        "emoji:read",
        "groups:history",
        "groups:read",
    }
    assert required <= bot_scopes


# ---------------------------------------------------------------------------
# slack_create_channel
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("eng-updates", "eng-updates"),
        ("#Eng-Updates", "eng-updates"),
        ("bughunt_qa-agent_web_2026-07-22", "bughunt_qa-agent_web_2026-07-22"),
        ("  daily_signup  ", "daily_signup"),
    ],
)
def test_normalize_slack_channel_name(name, expected):
    assert _mod.normalize_slack_channel_name(name) == expected


@pytest.mark.parametrize(
    "name",
    ["", "   ", "#", "!!!", "has spaces", "a" * 81],
)
def test_normalize_slack_channel_name_rejects_invalid(name):
    with pytest.raises(ValueError):
        _mod.normalize_slack_channel_name(name)


def test_create_channel_happy_path(client):
    client.conversations_create.return_value = {
        "channel": {"id": "CBUG1", "name": "bughunt_qa-agent_web_2026-07-22"}
    }

    result = _mod.slack_create_channel("bughunt_qa-agent_web_2026-07-22")

    assert result == {
        "ok": True,
        "created": True,
        "channel_id": "CBUG1",
        "name": "bughunt_qa-agent_web_2026-07-22",
    }
    client.conversations_create.assert_called_once_with(
        name="bughunt_qa-agent_web_2026-07-22", is_private=False
    )


def test_create_channel_strips_hash_prefix(client):
    client.conversations_create.return_value = {
        "channel": {"id": "CBUG2", "name": "eng-updates"}
    }

    _mod.slack_create_channel("#Eng-Updates")

    client.conversations_create.assert_called_once_with(
        name="eng-updates", is_private=False
    )


def test_create_channel_rejects_invalid_before_api(client):
    with pytest.raises(ValueError, match="non-empty"):
        _mod.slack_create_channel("")
    client.conversations_create.assert_not_called()


def test_create_channel_name_taken(client):
    client.conversations_create.side_effect = _slack_error("name_taken")

    with pytest.raises(RuntimeError, match="already exists"):
        _mod.slack_create_channel("eng-updates")


def test_create_channel_not_in_phase1_tools():
    assert _mod.slack_create_channel not in _mod.PHASE1_TOOLS


# ---------------------------------------------------------------------------
# slack_invite_usergroup_members
# ---------------------------------------------------------------------------


def test_invite_usergroup_members_happy_path(client):
    client.usergroups_users_list.return_value = {"users": ["U1", "U2"]}

    result = _mod.slack_invite_usergroup_members("C123", "S00000058")

    assert result == {
        "ok": True,
        "channel_id": "C123",
        "usergroup_id": "S00000058",
        "invited_count": 2,
    }
    client.usergroups_users_list.assert_called_once_with(usergroup="S00000058")
    client.conversations_invite.assert_called_once_with(
        channel="C123", users=["U1", "U2"], force=True
    )


def test_invite_usergroup_members_does_not_read_settings_default(client, monkeypatch):
    """The tool is generic — it must not fall back to any settings value.

    Sourcing the usergroup ID from ``settings.BUGHUNT_SLACK_USERGROUP_ID`` is
    the calling skill's job (via the ``{BUGHUNT_SLACK_USERGROUP_ID}`` skill
    placeholder), not the tool's.
    """
    monkeypatch.setattr(settings, "BUGHUNT_SLACK_USERGROUP_ID", "SDEFAULT")

    result = _mod.slack_invite_usergroup_members("C123")

    assert result == {
        "ok": True,
        "channel_id": "C123",
        "usergroup_id": "",
        "invited_count": 0,
    }
    client.usergroups_users_list.assert_not_called()
    client.conversations_invite.assert_not_called()


def test_invite_usergroup_members_noop_when_no_usergroup_passed(client):
    result = _mod.slack_invite_usergroup_members("C123")

    assert result == {
        "ok": True,
        "channel_id": "C123",
        "usergroup_id": "",
        "invited_count": 0,
    }
    client.usergroups_users_list.assert_not_called()
    client.conversations_invite.assert_not_called()


def test_invite_usergroup_members_noop_when_group_empty(client):
    client.usergroups_users_list.return_value = {"users": []}

    result = _mod.slack_invite_usergroup_members("C123", "S00000058")

    assert result["invited_count"] == 0
    client.conversations_invite.assert_not_called()


def test_invite_usergroup_members_wraps_lookup_error(client):
    client.usergroups_users_list.side_effect = _slack_error("invalid_auth")

    with pytest.raises(RuntimeError, match="listing members"):
        _mod.slack_invite_usergroup_members("C123", "S00000058")

    client.conversations_invite.assert_not_called()


def test_invite_usergroup_members_wraps_invite_error(client):
    client.usergroups_users_list.return_value = {"users": ["U1"]}
    client.conversations_invite.side_effect = _slack_error("ura_max_channels")

    with pytest.raises(RuntimeError, match="inviting usergroup"):
        _mod.slack_invite_usergroup_members("C123", "S00000058")


def test_invite_usergroup_members_not_in_phase1_tools():
    assert _mod.slack_invite_usergroup_members not in _mod.PHASE1_TOOLS
    assert _mod.slack_invite_usergroup_members not in _mod.PHASE2_TOOLS
    assert _mod.slack_create_channel not in _mod.PHASE2_TOOLS


# ---------------------------------------------------------------------------
# slack_archive_channel
# ---------------------------------------------------------------------------


def test_archive_channel_happy_path(client):
    client.conversations_info.return_value = {"channel": {"is_member": True}}

    result = _mod.slack_archive_channel("C123")

    assert result == {"ok": True, "channel_id": "C123"}
    client.conversations_archive.assert_called_once_with(channel="C123")


def test_archive_channel_already_archived(client):
    client.conversations_info.return_value = {"channel": {"is_member": True}}
    client.conversations_archive.side_effect = _slack_error("already_archived")

    result = _mod.slack_archive_channel("C123")

    assert result == {
        "ok": True,
        "channel_id": "C123",
        "already_archived": True,
    }


def test_archive_channel_not_a_member(client):
    client.conversations_info.return_value = {"channel": {"is_member": False}}

    with pytest.raises(RuntimeError, match="not a member"):
        _mod.slack_archive_channel("C123")

    client.conversations_archive.assert_not_called()


def test_archive_channel_wraps_api_error(client):
    client.conversations_info.return_value = {"channel": {"is_member": True}}
    client.conversations_archive.side_effect = _slack_error("invalid_auth")

    with pytest.raises(RuntimeError, match="archiving channel"):
        _mod.slack_archive_channel("C123")


def test_archive_channel_not_in_phase1_tools():
    assert _mod.slack_archive_channel not in _mod.PHASE1_TOOLS
    assert _mod.slack_archive_channel not in _mod.PHASE2_TOOLS
