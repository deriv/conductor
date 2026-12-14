"""Tests for discovery_agent.callbacks.artifact_management.load_screenshot_artifacts.

ADK wraps every tool result as a ``types.Part(function_response=...)`` — never as a
plain text part — so these tests build requests the way ADK actually constructs
them (see ``google.adk.flows.llm_flows.functions.__build_response_event``) rather
than the plain-text parts the callback used to (incorrectly) assume.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.genai import types

from discovery_agent.callbacks.artifact_management import (
    ARTIFACT_REF_REPLACEMENT,
    _flatten_response_text,
    _rewrite_response_strings,
    load_screenshot_artifacts,
    save_screenshot_artifact,
)


def _make_callback_context() -> MagicMock:
    ctx = MagicMock(spec=CallbackContext)
    ctx.agent_name = "web_quality_automation_engineer"
    ctx.load_artifact = AsyncMock(
        return_value=types.Part(
            inline_data=types.Blob(mime_type="image/png", data=b"fake-png-bytes")
        )
    )
    return ctx


def _function_response_content(
    *, name: str, response: dict, role: str = "user"
) -> types.Content:
    return types.Content(
        role=role,
        parts=[
            types.Part(
                function_response=types.FunctionResponse(name=name, response=response)
            )
        ],
    )


class TestFlattenAndRewriteHelpers:
    def test_flatten_walks_nested_dicts_and_lists(self) -> None:
        payload = {
            "content": [{"type": "text", "text": "Artifact ID: 1\nFilename: a.png"}]
        }
        assert "Artifact ID: 1" in _flatten_response_text(payload)

    def test_rewrite_preserves_structure(self) -> None:
        """Applies replace() to every string value while keeping dict/list shape and
        non-string values (e.g. ints) untouched."""
        payload = {"content": [{"type": "text", "text": "hello"}], "details": {"n": 1}}
        rewritten = _rewrite_response_strings(payload, lambda s: s.upper())
        assert rewritten == {
            "content": [{"type": "TEXT", "text": "HELLO"}],
            "details": {"n": 1},
        }


class TestSaveScreenshotArtifactDiskFallback:
    @pytest.mark.asyncio
    async def test_reads_file_despite_signed_url_query_string(
        self, tmp_path, monkeypatch
    ) -> None:
        """browser_tool signs _slack_screenshot_url via sign_media_url(), appending
        "?exp=...&sig=...". The disk-fallback path must strip that suffix before
        resolving the file, or local_path.exists() always misses and the screenshot
        is silently dropped (never becomes an artifact, so the LLM never sees it).
        """
        media_root = tmp_path / "browser-media"
        (media_root / "browser").mkdir(parents=True)
        (media_root / "browser" / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")

        from src.config.settings import settings as _settings

        monkeypatch.setattr(_settings, "BROWSER_MEDIA_PATH", str(media_root))

        tool = MagicMock()
        tool.name = "browser_tool"
        tool_context = MagicMock()
        tool_context.invocation_id = "e-test-invocation"
        tool_context.save_artifact = AsyncMock(return_value=42)

        signed_path = "/browser-media/browser/shot.png?exp=9999999999&sig=abc123"
        tool_response = {
            "content": [
                {"type": "text", "text": f"Screenshot saved to: {signed_path}"}
            ],
            "_slack_screenshot_url": signed_path,
        }

        result = await save_screenshot_artifact(
            tool=tool,
            args={"action": "screenshot"},
            tool_context=tool_context,
            tool_response=tool_response,
        )

        assert result is not None, (
            "signed query string must not block the disk fallback"
        )
        tool_context.save_artifact.assert_awaited_once()
        assert "Artifact ID: 42" in result["content"][0]["text"]


class TestLoadScreenshotArtifactsMobile:
    @pytest.mark.asyncio
    async def test_injects_image_for_mobile_tool_function_response(self) -> None:
        """mobile_tool's marker lives in response['result'], not part.text."""
        content = _function_response_content(
            name="mobile_tool",
            response={
                "result": (
                    "Screenshot captured and saved as artifact.\n"
                    "Artifact ID: 7\n"
                    "Filename: hub_1_abc.jpg\n"
                    "Saved to: /tmp/browser-media/hub/hub_1_abc.jpg"
                )
            },
        )
        llm_request = LlmRequest(contents=[content])
        ctx = _make_callback_context()

        result = await load_screenshot_artifacts(ctx, llm_request)

        assert result is None
        ctx.load_artifact.assert_awaited_once_with(filename="hub_1_abc.jpg")
        parts = llm_request.contents[0].parts
        assert any(p.inline_data is not None for p in parts), (
            "expected the loaded screenshot bytes to be appended to the content"
        )


class TestLoadScreenshotArtifactsBrowser:
    @pytest.mark.asyncio
    async def test_injects_image_for_browser_tool_function_response(self) -> None:
        """browser_tool's marker lives nested in response['content'][i]['text']."""
        content = _function_response_content(
            name="browser_tool",
            response={
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "Screenshot captured and saved as artifact.\n"
                            "Artifact ID: 3\n"
                            "Filename: screenshot_abc123.png"
                        ),
                    }
                ],
                "details": {"artifact_id": 3},
            },
        )
        llm_request = LlmRequest(contents=[content])
        ctx = _make_callback_context()

        result = await load_screenshot_artifacts(ctx, llm_request)

        assert result is None
        ctx.load_artifact.assert_awaited_once_with(filename="screenshot_abc123.png")
        parts = llm_request.contents[0].parts
        assert any(p.inline_data is not None for p in parts)


class TestStaleArtifactReplacement:
    @pytest.mark.asyncio
    async def test_old_function_response_ref_replaced_not_loaded(self) -> None:
        """A ref from an earlier turn is stripped from the response dict and never loaded."""
        stale_content = _function_response_content(
            name="mobile_tool",
            response={
                "result": "Screenshot captured and saved as artifact.\nArtifact ID: 1\nFilename: old.png"
            },
        )
        latest_content = types.Content(
            role="user", parts=[types.Part(text="why didn't the tap register?")]
        )
        llm_request = LlmRequest(contents=[stale_content, latest_content])
        ctx = _make_callback_context()

        await load_screenshot_artifacts(ctx, llm_request)

        ctx.load_artifact.assert_not_awaited()
        rewritten = (
            llm_request.contents[0].parts[0].function_response.response["result"]
        )
        assert ARTIFACT_REF_REPLACEMENT in rewritten
        assert "Artifact ID" not in rewritten
