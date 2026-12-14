"""TestMuMediaPlugin — persists TestMu screenshots to disk for Slack.

Runnable check for the bridge between TestMu MCP tool results (cloud
images) and every disk-based Slack upload rail in Conductor (cron runner, Slack
event handler, ``slack_send_message``).
"""

from __future__ import annotations

import base64
from unittest.mock import MagicMock

import pytest

from src.config.settings import settings as _settings
from src.plugins.testmu_media import TestMuMediaPlugin

_FAKE_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nfake-image-bytes").decode()


@pytest.fixture(autouse=True)
def _media_root(tmp_path, monkeypatch):
    """Point BROWSER_MEDIA_PATH at a temp dir and give sign_media_url a key."""
    monkeypatch.setattr(_settings, "BROWSER_MEDIA_PATH", str(tmp_path))
    monkeypatch.setattr(_settings, "SLACK_AUTH_SECRET_KEY", "a" * 64)
    monkeypatch.setattr(_settings, "TESTMU_SLACK_MAX_SCREENSHOTS", 5)
    monkeypatch.setattr(_settings, "TESTMU_SCREENSHOT_MAX_BYTES", 8 * 1024 * 1024)
    return tmp_path


def _tool(name: str) -> MagicMock:
    tool = MagicMock()
    tool.name = name
    return tool


@pytest.mark.asyncio
async def test_persists_inline_base64_screenshot(tmp_path) -> None:
    plugin = TestMuMediaPlugin()
    result = {
        "content": [
            {"type": "text", "text": "1 screenshot for session abc"},
            {"type": "image", "data": _FAKE_PNG, "mimeType": "image/png"},
        ]
    }

    rewritten = await plugin.after_tool_callback(
        tool=_tool("testmu_getSmartUIScreenshotInfo"),
        tool_args={},
        tool_context=MagicMock(),
        result=result,
    )

    assert rewritten is not None  # nosec
    assert rewritten["_slack_screenshot_url"].startswith("/browser-media/testmu/")
    assert rewritten["_slack_screenshot_description"]

    # No base64 image block leaks into the rewritten content — only text.
    assert all(block["type"] == "text" for block in rewritten["content"])
    saved_lines = [b["text"] for b in rewritten["content"] if "Saved to:" in b["text"]]
    assert len(saved_lines) == 1

    disk_path = saved_lines[0].removeprefix("Saved to: ")
    assert (tmp_path / "testmu").exists()
    from pathlib import Path

    assert Path(disk_path).read_bytes() == b"\x89PNG\r\n\x1a\nfake-image-bytes"


@pytest.mark.asyncio
async def test_non_testmu_tool_is_untouched() -> None:
    plugin = TestMuMediaPlugin()
    result = {
        "content": [{"type": "image", "data": _FAKE_PNG, "mimeType": "image/png"}]
    }

    rewritten = await plugin.after_tool_callback(
        tool=_tool("browser_tool"),
        tool_args={},
        tool_context=MagicMock(),
        result=result,
    )

    assert rewritten is None  # nosec — original result is used as-is


@pytest.mark.asyncio
async def test_no_images_in_result_is_untouched() -> None:
    plugin = TestMuMediaPlugin()
    result = {"content": [{"type": "text", "text": "No screenshots available."}]}

    rewritten = await plugin.after_tool_callback(
        tool=_tool("testmu_getSmartUIScreenshotInfo"),
        tool_args={},
        tool_context=MagicMock(),
        result=result,
    )

    assert rewritten is None  # nosec


@pytest.mark.asyncio
async def test_screenshot_cap_is_respected(monkeypatch) -> None:
    """More images than the cap: only the cap is persisted, the rest are noted."""
    monkeypatch.setattr(_settings, "TESTMU_SLACK_MAX_SCREENSHOTS", 2)
    plugin = TestMuMediaPlugin()
    result = {
        "content": [
            {"type": "image", "data": _FAKE_PNG, "mimeType": "image/png"}
            for _ in range(4)
        ]
    }

    rewritten = await plugin.after_tool_callback(
        tool=_tool("testmu_analyzeSmartUIRun"),
        tool_args={},
        tool_context=MagicMock(),
        result=result,
    )

    assert rewritten is not None  # nosec
    saved_lines = [
        b["text"] for b in rewritten["content"] if b["text"].startswith("Saved to:")
    ]
    assert len(saved_lines) == 2
    cap_notes = [
        b["text"] for b in rewritten["content"] if "were not persisted" in b["text"]
    ]
    assert len(cap_notes) == 1
    assert "2 additional screenshot(s)" in cap_notes[0]


@pytest.mark.asyncio
async def test_no_limit_persists_everything(monkeypatch) -> None:
    """``None`` (the default) means no cap: every screenshot is persisted."""
    monkeypatch.setattr(_settings, "TESTMU_SLACK_MAX_SCREENSHOTS", None)
    plugin = TestMuMediaPlugin()
    result = {
        "content": [
            {"type": "image", "data": _FAKE_PNG, "mimeType": "image/png"}
            for _ in range(8)
        ]
    }

    rewritten = await plugin.after_tool_callback(
        tool=_tool("testmu_analyzeSmartUIRun"),
        tool_args={},
        tool_context=MagicMock(),
        result=result,
    )

    assert rewritten is not None  # nosec
    saved_lines = [
        b["text"] for b in rewritten["content"] if b["text"].startswith("Saved to:")
    ]
    assert len(saved_lines) == 8
    assert not any("were not persisted" in b["text"] for b in rewritten["content"])


@pytest.mark.asyncio
async def test_oversized_image_is_rejected(monkeypatch) -> None:
    monkeypatch.setattr(_settings, "TESTMU_SCREENSHOT_MAX_BYTES", 4)
    plugin = TestMuMediaPlugin()
    result = {
        "content": [{"type": "image", "data": _FAKE_PNG, "mimeType": "image/png"}]
    }

    rewritten = await plugin.after_tool_callback(
        tool=_tool("testmu_getSmartUIScreenshotInfo"),
        tool_args={},
        tool_context=MagicMock(),
        result=result,
    )

    assert rewritten is None  # nosec — nothing persisted, original result kept
