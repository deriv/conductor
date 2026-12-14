"""Tests for agent_html_storage + the design_and_publish_html tool."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import src.tools.agent_html_storage as _mod
from src.tools.agent_html_storage import store_html_document, upload_agent_html
from src.tools.html_designer import _strip_code_fence, design_and_publish_html

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_storage_client(bucket_names: list[str] | None = None) -> MagicMock:
    """Return a mock Supabase client whose storage API records calls."""
    client = MagicMock()
    buckets = [SimpleNamespace(name=n) for n in (bucket_names or [])]
    client.storage.list_buckets.return_value = buckets
    return client


def _make_tool_context(session_id: str = "sess-abc") -> MagicMock:
    """Return a mock ToolContext with a resolvable session id."""
    ctx = MagicMock()
    ctx._invocation_context = SimpleNamespace(  # noqa: SLF001
        session=SimpleNamespace(id=session_id)
    )
    ctx.invocation_id = "inv-fallback"
    return ctx


# ---------------------------------------------------------------------------
# upload_agent_html
# ---------------------------------------------------------------------------


class TestUploadAgentHtml:
    def setup_method(self) -> None:
        # Clear the module-level caches before each test.
        _mod._client_cache.clear()  # noqa: SLF001
        _mod._bucket_verified.clear()  # noqa: SLF001

    def test_uploads_with_html_content_type(self) -> None:
        client = _make_storage_client(bucket_names=["agent-html"])

        with (
            patch(
                "src.tools.agent_html_storage._get_or_create_client",
                return_value=client,
            ),
            patch("src.tools.agent_html_storage.settings") as mock_settings,
        ):
            mock_settings.CORE_AUTOMATION_SUPABASE_URL = "https://example.supabase.co"
            mock_settings.CORE_AUTOMATION_SUPABASE_API_KEY = "test-key"
            mock_settings.AGENT_HTML_BUCKET = "agent-html"

            result = upload_agent_html(
                object_path="sess-abc/000_test.html",
                html="<html><body>hello</body></html>",
            )

        assert result == "sess-abc/000_test.html"
        upload_call = client.storage.from_("agent-html").upload.call_args
        assert upload_call is not None
        assert (
            upload_call.kwargs["file_options"]["content-type"]
            == "text/html; charset=utf-8"
        )

    def test_creates_bucket_if_missing(self) -> None:
        client = _make_storage_client(bucket_names=[])  # bucket does not exist yet

        with (
            patch(
                "src.tools.agent_html_storage._get_or_create_client",
                return_value=client,
            ),
            patch("src.tools.agent_html_storage.settings") as mock_settings,
        ):
            mock_settings.CORE_AUTOMATION_SUPABASE_URL = "https://example.supabase.co"
            mock_settings.CORE_AUTOMATION_SUPABASE_API_KEY = "test-key"
            mock_settings.AGENT_HTML_BUCKET = "agent-html"

            upload_agent_html(object_path="sess/x.html", html="<html></html>")

        client.storage.create_bucket.assert_called_once_with(
            "agent-html", options={"public": False}
        )

    def test_raises_without_credentials(self) -> None:
        with (
            patch("src.tools.agent_html_storage.settings") as mock_settings,
        ):
            mock_settings.CORE_AUTOMATION_SUPABASE_URL = ""
            mock_settings.CORE_AUTOMATION_SUPABASE_API_KEY = None
            mock_settings.AGENT_HTML_BUCKET = "agent-html"

            with pytest.raises(RuntimeError, match="CORE_AUTOMATION_SUPABASE"):
                upload_agent_html(object_path="sess/x.html", html="<html></html>")


# ---------------------------------------------------------------------------
# store_html_document
# ---------------------------------------------------------------------------


class TestStoreHtmlDocument:
    def setup_method(self) -> None:
        _mod._client_cache.clear()  # noqa: SLF001
        _mod._bucket_verified.clear()  # noqa: SLF001

    def _patched_upload(self, object_path: str, html: str) -> str:
        return object_path

    def test_object_key_starts_with_session_id(self) -> None:
        ctx = _make_tool_context("my-session-id")

        with patch("src.tools.agent_html_storage.upload_agent_html") as mock_upload:
            mock_upload.side_effect = self._patched_upload
            result = store_html_document(
                html="<!DOCTYPE html><html><body>hi</body></html>",
                title="My Report",
                tool_context=ctx,
            )

        assert result["success"] is True
        assert result["object_path"].startswith("my-session-id/")
        assert result["object_path"].endswith(".html")

    def test_rejects_empty_html(self) -> None:
        ctx = _make_tool_context()
        result = store_html_document(html="", title="Empty", tool_context=ctx)
        assert result["success"] is False
        assert "empty" in result["error"].lower()

    def test_rejects_whitespace_only_html(self) -> None:
        ctx = _make_tool_context()
        result = store_html_document(html="   \n\t  ", title="WS", tool_context=ctx)
        assert result["success"] is False

    def test_rejects_oversized_html(self) -> None:
        ctx = _make_tool_context()
        big = "x" * (5 * 1024 * 1024 + 1)
        result = store_html_document(html=big, title="Big", tool_context=ctx)
        assert result["success"] is False
        assert "large" in result["error"].lower()

    def test_falls_back_to_invocation_id_when_no_session(self) -> None:
        ctx = MagicMock()
        ctx._invocation_context = None  # noqa: SLF001
        ctx.invocation_id = "inv-xyz"

        with patch("src.tools.agent_html_storage.upload_agent_html") as mock_upload:
            mock_upload.side_effect = self._patched_upload
            result = store_html_document(
                html="<html><body>x</body></html>",
                title="page",
                tool_context=ctx,
            )

        assert result["success"] is True
        assert result["object_path"].startswith("inv-xyz/")

    def test_returns_error_on_upload_failure(self) -> None:
        ctx = _make_tool_context("sess-fail")

        with patch(
            "src.tools.agent_html_storage.upload_agent_html",
            side_effect=Exception("bucket down"),
        ):
            result = store_html_document(
                html="<html><body>x</body></html>",
                title="page",
                tool_context=ctx,
            )

        assert result["success"] is False
        assert "bucket down" in result["error"]


# ---------------------------------------------------------------------------
# design_and_publish_html  (sub-agent generation + parent-context publish)
# ---------------------------------------------------------------------------


class TestStripCodeFence:
    def test_strips_html_fence(self) -> None:
        wrapped = "```html\n<!DOCTYPE html><p>hi</p>\n```"
        assert _strip_code_fence(wrapped) == "<!DOCTYPE html><p>hi</p>"

    def test_passthrough_when_no_fence(self) -> None:
        raw = "<!DOCTYPE html><p>hi</p>"
        assert _strip_code_fence(raw) == raw


class TestDesignAndPublishHtml:
    def test_rejects_blank_request(self) -> None:
        ctx = _make_tool_context()
        result = design_and_publish_html(request="  ", title="x", tool_context=ctx)
        assert result["success"] is False

    def test_generates_then_publishes_in_parent_context(self) -> None:
        ctx = _make_tool_context("parent-sess")
        designer = MagicMock()
        designer.run_async = AsyncMock(
            return_value="```html\n<!DOCTYPE html><body>ok</body></html>\n```"
        )

        with (
            patch("src.tools.html_designer._html_designer_tool", return_value=designer),
            patch(
                "src.tools.html_designer.store_html_document",
                return_value={
                    "success": True,
                    "object_path": "parent-sess/x.html",
                    "url": "https://example.com/canvases/parent-sess/x.html",
                },
            ) as mock_store,
        ):
            result = design_and_publish_html(
                request="a status table", title="Status", tool_context=ctx
            )

        assert result["success"] is True
        # Designer invoked with the request, published in the *parent* tool ctx.
        designer.run_async.assert_awaited_once()
        stored = mock_store.call_args.kwargs
        assert stored["tool_context"] is ctx
        assert stored["html"] == "<!DOCTYPE html><body>ok</body></html>"

    def test_returns_error_when_generation_raises(self) -> None:
        ctx = _make_tool_context()
        designer = MagicMock()
        designer.run_async = AsyncMock(side_effect=Exception("model down"))

        with patch(
            "src.tools.html_designer._html_designer_tool", return_value=designer
        ):
            result = design_and_publish_html(request="x", title="x", tool_context=ctx)

        assert result["success"] is False
        assert "model down" in result["error"]
