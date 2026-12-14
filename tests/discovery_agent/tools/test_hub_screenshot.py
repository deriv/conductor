"""Hub screenshot helper — persist Appium hub PNG on the ADK server."""

from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from discovery_agent.tools import hub_screenshot as hub_mod


def _png_b64() -> str:
    return base64.b64encode(b"\x89PNG\r\n\x1a\nhub-shot").decode()


def _real_png(*, size: tuple[int, int] = (800, 1600)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, (40, 80, 160)).save(buf, format="PNG")
    return buf.getvalue()


def _tool_context(*, artifact_id: int = 7) -> MagicMock:
    ctx = MagicMock()
    ctx.save_artifact = MagicMock(return_value=artifact_id)
    return ctx


def _http_ok(b64: str | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"value": b64 if b64 is not None else _png_b64()}
    return resp


@pytest.fixture
def _media_root(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_mod.settings, "BROWSER_MEDIA_PATH", str(tmp_path))
    monkeypatch.setattr(hub_mod.settings, "SLACK_AUTH_SECRET_KEY", "a" * 64)
    monkeypatch.setattr(
        hub_mod.settings, "MOBILE_TOOL_SCREENSHOT_MAX_BYTES", 8 * 1024 * 1024
    )
    monkeypatch.setattr(hub_mod.settings, "TESTMU_USERNAME", "lt-user")
    monkeypatch.setattr(hub_mod.settings, "TESTMU_ACCESS_KEY", "lt-secret")
    return tmp_path


def test_rejects_invalid_session_id(_media_root) -> None:
    result = hub_mod.hub_screenshot("../etc/passwd", _tool_context())
    assert result["error"] == "invalid_session_id"  # nosec


def test_persists_png_and_artifact(tmp_path, _media_root) -> None:
    ctx = _tool_context(artifact_id=11)
    with patch("discovery_agent.tools.hub_screenshot.httpx.Client") as client_cls:
        client = MagicMock()
        client.get = MagicMock(return_value=_http_ok())
        client_cls.return_value.__enter__ = MagicMock(return_value=client)
        client_cls.return_value.__exit__ = MagicMock(return_value=None)
        result = hub_mod.hub_screenshot("abc12345session", ctx)

    assert result.get("error") is None  # nosec
    text = result["result"]
    assert "Artifact ID: 11" in text  # nosec
    assert "Filename: hub_" in text  # nosec
    assert "Saved to: " in text  # nosec
    assert result["_slack_screenshot_url"].startswith("/browser-media/hub/")  # nosec
    disk_path = text.split("Saved to: ", 1)[1].strip()
    assert Path(disk_path).exists()  # nosec
    assert Path(disk_path).read_bytes() == b"\x89PNG\r\n\x1a\nhub-shot"  # nosec
    assert (tmp_path / "hub").is_dir()  # nosec
    ctx.save_artifact.assert_called_once()
    _args, kwargs = client.get.call_args
    assert kwargs["auth"] == ("lt-user", "lt-secret")  # nosec
    assert "abc12345session" in _args[0]  # nosec


def test_compresses_valid_png_to_jpeg(_media_root) -> None:
    png = _real_png()
    ctx = _tool_context(artifact_id=12)
    with patch("discovery_agent.tools.hub_screenshot.httpx.Client") as client_cls:
        client = MagicMock()
        client.get = MagicMock(return_value=_http_ok(base64.b64encode(png).decode()))
        client_cls.return_value.__enter__ = MagicMock(return_value=client)
        client_cls.return_value.__exit__ = MagicMock(return_value=None)
        result = hub_mod.hub_screenshot("abc12345session", ctx)

    assert result.get("error") is None  # nosec
    text = result["result"]
    assert "Filename: hub_" in text  # nosec
    assert ".jpg" in text  # nosec
    disk_path = text.split("Saved to: ", 1)[1].strip()
    saved = Path(disk_path).read_bytes()
    assert saved.startswith(b"\xff\xd8")  # nosec
    assert saved != png  # nosec
    artifact = ctx.save_artifact.call_args.kwargs["artifact"]
    assert artifact.inline_data.mime_type == "image/jpeg"  # nosec
    assert artifact.inline_data.data == saved  # nosec


def test_size_cap_applies_after_compress(_media_root, monkeypatch) -> None:
    raw = b"\x89PNG" + b"x" * 200
    monkeypatch.setattr(hub_mod.settings, "MOBILE_TOOL_SCREENSHOT_MAX_BYTES", 50)
    jpeg = b"\xff\xd8small"
    ctx = _tool_context()
    with (
        patch("discovery_agent.tools.hub_screenshot.httpx.Client") as client_cls,
        patch.object(hub_mod, "_compress_hub_image", return_value=(jpeg, "image/jpeg")),
    ):
        client = MagicMock()
        client.get = MagicMock(return_value=_http_ok(base64.b64encode(raw).decode()))
        client_cls.return_value.__enter__ = MagicMock(return_value=client)
        client_cls.return_value.__exit__ = MagicMock(return_value=None)
        result = hub_mod.hub_screenshot("abc12345session", ctx)

    assert result.get("error") is None  # nosec
    disk_path = result["result"].split("Saved to: ", 1)[1].strip()
    assert Path(disk_path).read_bytes() == jpeg  # nosec


def test_decodes_wrapped_appium_base64(_media_root) -> None:
    """Appium wraps screenshot base64; strict validate=True used to reject it."""
    wrapped = "\n".join(_png_b64()[i : i + 16] for i in range(0, len(_png_b64()), 16))
    ctx = _tool_context()
    with patch("discovery_agent.tools.hub_screenshot.httpx.Client") as client_cls:
        client = MagicMock()
        client.get = MagicMock(return_value=_http_ok(wrapped))
        client_cls.return_value.__enter__ = MagicMock(return_value=client)
        client_cls.return_value.__exit__ = MagicMock(return_value=None)
        result = hub_mod.hub_screenshot("abc12345session", ctx)

    assert result.get("error") is None  # nosec
    assert "Saved to: " in result["result"]  # nosec


def test_always_sets_slack_url(_media_root) -> None:
    with patch("discovery_agent.tools.hub_screenshot.httpx.Client") as client_cls:
        client = MagicMock()
        client.get = MagicMock(return_value=_http_ok())
        client_cls.return_value.__enter__ = MagicMock(return_value=client)
        client_cls.return_value.__exit__ = MagicMock(return_value=None)
        result = hub_mod.hub_screenshot("abc12345session", _tool_context())

    assert result["_slack_screenshot_url"].startswith("/browser-media/hub/")  # nosec
    assert result["_slack_screenshot_description"] == "hub screenshot"  # nosec


def test_post_to_slack_false_omits_slack_url(_media_root) -> None:
    with patch("discovery_agent.tools.hub_screenshot.httpx.Client") as client_cls:
        client = MagicMock()
        client.get = MagicMock(return_value=_http_ok())
        client_cls.return_value.__enter__ = MagicMock(return_value=client)
        client_cls.return_value.__exit__ = MagicMock(return_value=None)
        result = hub_mod.hub_screenshot(
            "abc12345session",
            _tool_context(),
            post_to_slack=False,
        )

    assert "Saved to: " in result["result"]  # nosec
    assert "_slack_screenshot_url" not in result  # nosec
    assert "_slack_screenshot_description" not in result  # nosec


def test_404_is_session_dead(_media_root) -> None:
    resp = MagicMock()
    resp.status_code = 404
    with patch("discovery_agent.tools.hub_screenshot.httpx.Client") as client_cls:
        client = MagicMock()
        client.get = MagicMock(return_value=resp)
        client_cls.return_value.__enter__ = MagicMock(return_value=client)
        client_cls.return_value.__exit__ = MagicMock(return_value=None)
        result = hub_mod.hub_screenshot("abc12345session", _tool_context())

    assert result["error"] == "session_dead"  # nosec


def test_never_returns_base64(_media_root) -> None:
    raw = _png_b64()
    with patch("discovery_agent.tools.hub_screenshot.httpx.Client") as client_cls:
        client = MagicMock()
        client.get = MagicMock(return_value=_http_ok(raw))
        client_cls.return_value.__enter__ = MagicMock(return_value=client)
        client_cls.return_value.__exit__ = MagicMock(return_value=None)
        result = hub_mod.hub_screenshot("abc12345session", _tool_context())

    assert raw not in str(result)  # nosec
