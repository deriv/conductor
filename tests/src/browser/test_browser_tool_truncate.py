"""Tests for browser tool payload truncation helpers."""

import httpx

from src.browser.browser_tool import (
    _READABILITY_MAX_CHARS,
    _TOOL_ERROR_MAX_CHARS,
    _short_browser_error,
    _truncate_browser_tool_payload,
)


def test_truncate_browser_tool_payload_caps_text() -> None:
    huge = "x" * (_READABILITY_MAX_CHARS + 500)
    result = {
        "content": [{"type": "text", "text": huge}],
        "details": {"format": "parsed"},
    }
    out = _truncate_browser_tool_payload(result)
    text = out["content"][0]["text"]
    assert len(text) < len(huge)  # nosec
    assert text.endswith("…[truncated]")  # nosec
    assert _TOOL_ERROR_MAX_CHARS < _READABILITY_MAX_CHARS  # nosec


def test_short_browser_error_includes_bounded_sidecar_diagnostic() -> None:
    error = httpx.HTTPStatusError(
        "Server error '500 Internal Server Error' for url 'http://browser/act'",
        request=httpx.Request("POST", "http://browser/act"),
        response=httpx.Response(
            500,
            json={"error": "Click action failed", "details": "stale selector"},
        ),
    )

    message = _short_browser_error(error)

    assert "Click action failed" in message  # nosec
    assert "stale selector" in message  # nosec


def test_short_browser_error_caps_large_sidecar_response() -> None:
    error = httpx.HTTPStatusError(
        "Server error '500 Internal Server Error' for url 'http://browser/act'",
        request=httpx.Request("POST", "http://browser/act"),
        response=httpx.Response(500, text="x" * (_TOOL_ERROR_MAX_CHARS + 500)),
    )

    message = _short_browser_error(error)

    assert len(message) > _TOOL_ERROR_MAX_CHARS  # nosec — includes marker
    assert message.endswith("…[truncated]")  # nosec
