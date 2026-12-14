"""Tests for browser_tool ``savePath`` captures (snapshot / act kind=evaluate).

The point of ``savePath`` is that a *whole* page reaches disk: untruncated (the inline
payload cap would otherwise cut a real page short) and unstripped (``data-adk-hidden``
elements are the collapsed nav/modals a rebuild needs). These tests pin both, plus the
``/tmp/`` boundary and the fact that omitting ``savePath`` keeps today's behaviour.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.browser import browser_tool as bt

_HIDDEN_MARKER = '<nav data-adk-hidden="true">mobile menu</nav>'


def _big_html(pad_chars: int) -> str:
    return (
        "<html><body>"
        + _HIDDEN_MARKER
        + '<a href="https://example.com/plans">Plans</a>'
        + ("<p>" + "x" * pad_chars + "</p>")
        + "</body></html>"
    )


class _FakeClient:
    """Minimal BrowserClient stand-in for the snapshot/evaluate paths."""

    def __init__(self, html: str):
        self._html = html

    def act(self, body: dict, _profile: str | None = None) -> dict:
        fn = body.get("fn") or ""
        if fn == bt._IS_FLUTTER_WEB_JS:
            return {"result": False}
        # _GET_HTML_JS / _GET_BODY_HTML_JS both return {html, url, title}.
        return {
            "result": json.dumps(
                {
                    "html": self._html,
                    "url": "https://example.com/",
                    "title": "Example",
                }
            )
        }

    def snapshot(self, **_kwargs) -> dict:
        return {"frames": []}


def _run_html_full(params: dict, html: str) -> dict:
    return bt._html_full_snapshot(params, _FakeClient(html), None, None)


def _summary(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


# ---------------------------------------------------------------------------
# snapshot + savePath
# ---------------------------------------------------------------------------


def test_snapshot_savepath_writes_untruncated_html(tmp_path: Path) -> None:
    html = _big_html(bt._READABILITY_MAX_CHARS + 5_000)
    save_path = f"/tmp/{tmp_path.name}-capture/page.html"  # nosec B108

    result = _run_html_full({"savePath": save_path}, html)

    written = Path(save_path).read_text(encoding="utf-8")
    assert len(written) > bt._READABILITY_MAX_CHARS
    assert "truncated" not in written
    summary = _summary(result)
    assert summary["saved"] is True
    assert summary["truncated"] is False
    assert summary["bytes"] == len(written.encode("utf-8"))
    assert summary["format"] == "html_full"
    assert summary["url"] == "https://example.com/"
    # The document itself must not come back inline — that is the whole point.
    assert _HIDDEN_MARKER not in result["content"][0]["text"]


def test_snapshot_savepath_keeps_hidden_elements(tmp_path: Path) -> None:
    save_path = f"/tmp/{tmp_path.name}-hidden/page.html"  # nosec B108

    _run_html_full({"savePath": save_path}, _big_html(10))

    assert _HIDDEN_MARKER in Path(save_path).read_text(encoding="utf-8")


def test_snapshot_without_savepath_still_truncates_and_strips() -> None:
    html = _big_html(bt._READABILITY_MAX_CHARS + 5_000)

    result = _run_html_full({}, html)

    text = result["content"][0]["text"]
    assert text.endswith("<!-- ...truncated -->")
    # strip_hidden_elements still applies on the inline path.
    assert _HIDDEN_MARKER not in text
    assert "saved" not in text


def test_snapshot_savepath_carries_text_for_href_indexing(tmp_path: Path) -> None:
    """The capture must still feed the nav-target memory.

    Otherwise a later ``navigate`` to a link seen only in a capture would be
    rejected by ``_require_known_nav_target``.
    """
    save_path = f"/tmp/{tmp_path.name}-hrefs/page.html"  # nosec B108

    result = _run_html_full({"savePath": save_path}, _big_html(10))

    assert "https://example.com/plans" in result["capture_text"]
    assert result["details"]["url"] == "https://example.com/"


def test_html_body_savepath_writes_capture(tmp_path: Path) -> None:
    save_path = f"/tmp/{tmp_path.name}-body/body.html"  # nosec B108

    result = bt._html_body_snapshot(
        {"savePath": save_path}, _FakeClient(_big_html(10)), None, None
    )

    assert _summary(result)["format"] == "html_body"
    assert _HIDDEN_MARKER in Path(save_path).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# path validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_path",
    ["/etc/passwd", "relative/page.html", "/tmp/../etc/page.html"],  # nosec B108
)
def test_validate_save_path_rejects_unsafe_targets(bad_path: str) -> None:
    with pytest.raises(ValueError, match="savePath"):
        bt._validate_save_path(bad_path)


def test_snapshot_savepath_rejects_path_outside_tmp() -> None:
    with pytest.raises(ValueError, match="savePath"):
        _run_html_full({"savePath": "/etc/page.html"}, _big_html(10))


def test_read_save_path_returns_none_when_absent() -> None:
    assert bt._read_save_path({}) is None


# ---------------------------------------------------------------------------
# _write_capture
# ---------------------------------------------------------------------------


def test_write_capture_omits_carrier_unless_requested(tmp_path: Path) -> None:
    save_path = f"/tmp/{tmp_path.name}-eval/styles.json"  # nosec B108

    result = bt._write_capture("[1,2,3]", save_path, fmt="evaluate")

    # No carrier on the evaluate path, so the payload cannot leak back inline.
    assert "capture_text" not in result
    assert Path(save_path).read_text(encoding="utf-8") == "[1,2,3]"
    assert _summary(result)["format"] == "evaluate"


def test_evaluate_savepath_rejects_empty_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_path = f"/tmp/{tmp_path.name}-empty/styles.json"  # nosec B108
    captured: dict[str, str] = {}

    def fake_act(self: object, request: dict, profile: str | None = None) -> dict:
        captured["fn"] = str(request.get("fn") or "")
        return {"ok": True, "result": None}

    monkeypatch.setattr(bt.BrowserClient, "act", fake_act)
    tool = bt.create_browser_tool()
    result = tool(
        SimpleNamespace(invocation_id="eval-empty"),
        {
            "action": "act",
            "kind": "evaluate",
            "fn": "(() => { const q = document.querySelector; })",
            "savePath": save_path,
        },
    )
    text = _summary(result)
    assert text["ok"] is False
    assert text["error"] == "evaluate_returned_empty"
    assert captured["fn"].startswith("() =>")
    assert not Path(save_path).exists()


def test_write_capture_creates_parent_directories(tmp_path: Path) -> None:
    save_path = f"/tmp/{tmp_path.name}-deep/a/b/c.json"  # nosec B108

    (bt._write_capture("{}", save_path, fmt="evaluate"))

    assert Path(save_path).is_file()


def test_write_capture_uses_executor_workspace_when_session_is_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later read_text_file(/tmp/...) must find a savePath capture."""
    captured: dict[str, object] = {}

    def fake_write(endpoint: str, payload: dict) -> dict:
        captured["endpoint"] = endpoint
        captured["payload"] = payload
        return {"success": True, "path": payload["path"]}

    monkeypatch.setattr(
        bt,
        "resolve_executor_hosted_path",
        lambda _path: ("session-1", "/workspace/exec/session-1/capture.txt"),
    )
    monkeypatch.setattr(bt, "call_executor_file_op", fake_write)

    result = bt._write_capture("capture body", "/tmp/capture.txt", fmt="parsed")

    assert captured["endpoint"] == "write"  # nosec
    assert captured["payload"] == {  # nosec
        "session_name": "session-1",
        "path": "/workspace/exec/session-1/capture.txt",
        "content": "capture body",
    }
    assert _summary(result)["path"] == "/tmp/capture.txt"  # nosec


# ---------------------------------------------------------------------------
# _write_capture_bytes (screenshot savePath)
# ---------------------------------------------------------------------------


def test_write_capture_bytes_uses_executor_workspace_when_session_is_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Screenshot savePath must follow the same routing as text captures.

    Writing only to conductor-server's private /tmp left the PNG invisible to
    ``upload_screenshot_to_github``, which resolves /tmp onto the executor —
    so filed issues embedded "(upload failed)" instead of the screenshot.
    """
    captured: dict[str, object] = {}

    def fake_write(endpoint: str, payload: dict) -> dict:
        captured["endpoint"] = endpoint
        captured["payload"] = payload
        return {"success": True, "path": payload["path"]}

    monkeypatch.setattr(
        bt,
        "resolve_executor_hosted_path",
        lambda _path: ("session-1", "/workspace/exec/session-1/shot.png"),
    )
    monkeypatch.setattr(bt, "call_executor_file_op", fake_write)

    executor_path = bt._write_capture_bytes(b"\x89PNG-BYTES", "/tmp/shot.png")

    assert executor_path == "/workspace/exec/session-1/shot.png"  # nosec
    assert captured["endpoint"] == "write_binary"  # nosec
    assert captured["payload"] == {  # nosec
        "session_name": "session-1",
        "path": "/workspace/exec/session-1/shot.png",
        "content_base64": base64.b64encode(b"\x89PNG-BYTES").decode("ascii"),
    }


def test_write_capture_bytes_writes_locally_without_session(tmp_path: Path) -> None:
    save_path = f"/tmp/{tmp_path.name}-shot/shot.png"  # nosec B108

    executor_path = bt._write_capture_bytes(b"\x89PNG", save_path)

    assert executor_path is None  # nosec
    assert Path(save_path).read_bytes() == b"\x89PNG"  # nosec


def test_screenshot_savepath_preserves_requested_png_before_compression(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Evidence saved as PNG must not be silently transcoded to JPEG."""
    source_png = b"\x89PNG\r\n\x1a\noriginal-browser-screenshot"
    compressed_jpeg = b"\xff\xd8compressed-model-copy\xff\xd9"
    captured: dict[str, bytes] = {}
    media_path = tmp_path / "browser" / "compressed.jpg"

    def fake_screenshot(self, **_kwargs):
        return {
            "image": base64.b64encode(source_png).decode("ascii"),
            "type": "image/png",
            "url": "https://example.com/review",
        }

    def fake_save_media_buffer(**kwargs):
        captured["model_copy"] = kwargs["buffer"]
        return {"path": str(media_path)}

    def fake_write_capture_bytes(data: bytes, _save_path: str):
        captured["save_path"] = data
        return "/workspace/exec/session/review.png"

    monkeypatch.setattr(bt.BrowserClient, "screenshot", fake_screenshot)
    monkeypatch.setattr(
        bt,
        "adaptive_compress",
        lambda *_args, **_kwargs: (compressed_jpeg, "image/jpeg", "test"),
    )
    monkeypatch.setattr(bt, "save_media_buffer", fake_save_media_buffer)
    monkeypatch.setattr(bt, "_write_capture_bytes", fake_write_capture_bytes)
    monkeypatch.setattr(bt.settings, "BROWSER_MEDIA_PATH", str(tmp_path))

    tool = bt.create_browser_tool()
    result = tool(
        SimpleNamespace(invocation_id="savepath-format-test"),
        {
            "action": "screenshot",
            "type": "png",
            "description": "Review before Confirm",
            "savePath": "/tmp/review.png",  # nosec B108
        },
    )

    assert captured["model_copy"] == compressed_jpeg  # nosec
    assert captured["save_path"] == source_png  # nosec
    assert result["content"][0]["text"].endswith(  # nosec
        "Also saved to: /tmp/review.png"
    )
