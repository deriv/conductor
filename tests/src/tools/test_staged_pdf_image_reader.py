"""Tests for get_pdf_image staged PDF image tool."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.tools.staged_pdf_image_reader import get_pdf_image


@pytest.mark.asyncio
async def test_get_pdf_image_saves_artifact_and_returns_marker(
    tmp_path: Path,
) -> None:
    cache_file = tmp_path / "img.png"
    cache_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    tool_context = MagicMock()
    tool_context.save_artifact = AsyncMock(return_value=42)

    with (
        patch(
            "src.tools.staged_pdf_image_reader._ensure_cached",
            return_value=cache_file,
        ),
        patch(
            "src.tools.staged_pdf_image_reader._validate_object_path",
            return_value=None,
        ),
    ):
        result = get_pdf_image("ts/abc_img0.png", tool_context)

    assert result["error"] is None  # nosec
    assert "Artifact ID: 42" in result["result"]  # nosec
    assert "Filename:" in result["result"]  # nosec
    tool_context.save_artifact.assert_awaited_once()
    call_kwargs = tool_context.save_artifact.await_args.kwargs
    assert call_kwargs["artifact"].inline_data.mime_type == "image/png"  # nosec
    assert call_kwargs["artifact"].inline_data.data.startswith(b"\x89PNG")  # nosec


@pytest.mark.asyncio
async def test_get_pdf_image_rejects_invalid_object_path() -> None:
    tool_context = MagicMock()
    result = get_pdf_image("../evil.png", tool_context)
    assert result["error"]  # nosec
    assert result["result"] == ""  # nosec
    tool_context.save_artifact.assert_not_called()


@pytest.mark.asyncio
async def test_get_pdf_image_download_failure() -> None:
    tool_context = MagicMock()
    with (
        patch(
            "src.tools.staged_pdf_image_reader._validate_object_path",
            return_value=None,
        ),
        patch(
            "src.tools.staged_pdf_image_reader._ensure_cached",
            side_effect=RuntimeError("download failed"),
        ),
    ):
        result = get_pdf_image("ts/missing.png", tool_context)

    assert "download failed" in result["error"]  # nosec
    assert result["result"] == ""  # nosec
