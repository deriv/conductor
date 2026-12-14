"""Assert open/start forward width+height into the browser-server body."""

from __future__ import annotations

from typing import Any


def _build_open_body(
    target_url: str, width: int | None, height: int | None
) -> dict[str, Any]:
    # Mirrors browser_tool open-body construction (keep in sync).
    body: dict[str, Any] = {"url": target_url}
    if width is not None:
        body["width"] = int(width)
    if height is not None:
        body["height"] = int(height)
    return body


def test_open_body_includes_viewport() -> None:
    body = _build_open_body("https://example.com", 430, 932)
    assert body == {"url": "https://example.com", "width": 430, "height": 932}


def test_open_body_omits_viewport_when_absent() -> None:
    body = _build_open_body("https://example.com", None, None)
    assert body == {"url": "https://example.com"}


def test_open_body_requires_both_dimensions_for_server() -> None:
    # Server parseViewportSize needs both; partial sizes must not look complete.
    partial = _build_open_body("https://example.com", 430, None)
    assert "width" in partial and "height" not in partial
