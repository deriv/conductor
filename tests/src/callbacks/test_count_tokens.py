"""Tests for token counting in src/callbacks/context_manager.py."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from google.genai import types  # noqa: E402
from pydantic import BaseModel

from src.callbacks.context_manager import (  # noqa: E402
    IMAGE_PART_TOKEN_COST,
    count_tokens,
)


class _FakeLoadMemoryResponse(BaseModel):
    """Stand-in for ADK LoadMemoryResponse (Pydantic model in production)."""

    memories: list[dict[str, str]] = [{"content": "User prefers dark mode."}]


def test_count_tokens_dict_with_pydantic_values() -> None:
    """Dicts nested in function responses may contain non-JSON-serializable models."""
    payload = {"result": _FakeLoadMemoryResponse()}
    assert count_tokens(payload) > 0


def test_count_tokens_pydantic_model_directly() -> None:
    assert count_tokens(_FakeLoadMemoryResponse()) > 0


def test_count_tokens_function_response_part() -> None:
    part = MagicMock()
    part.text = None
    part.function_call = None
    part.function_response = MagicMock(
        name="load_memory",
        response={"result": _FakeLoadMemoryResponse()},
    )
    assert count_tokens(part) > 0


# ---------------------------------------------------------------------------
# Part / Content branch dispatch
#
# ``types.Part`` and ``types.Content`` are both pydantic models.  When the
# generic ``BaseModel`` branch was checked first, these two branches were dead
# code and every part was routed through ``model_dump()`` -> indented JSON.
# ---------------------------------------------------------------------------


def test_text_part_counted_as_text_not_serialized_model() -> None:
    """A short text part must cost a handful of tokens, not ~100.

    Routed through ``model_dump()`` this measured 112 tokens because every
    unset field ("text": null, "inline_data": null, ...) was serialized and
    counted.
    """
    part = types.Part(text="hello world")
    tokens = count_tokens(part)
    assert 0 < tokens < 30  # nosec


def test_image_part_costs_a_flat_image_price_not_its_bytes() -> None:
    """Image bytes must never be stringified into the count.

    A 1.4 MB screenshot previously measured 3,672,162 tokens — enough on its own
    to look like a 3x context overflow — because the base64 payload was counted
    as text.
    """
    blob = b"\x89PNG\r\n\x1a\n" + b"\x00" * 1_400_000
    part = types.Part(inline_data=types.Blob(mime_type="image/png", data=blob))
    tokens = count_tokens(part)
    assert tokens < IMAGE_PART_TOKEN_COST * 2  # nosec
    assert tokens >= IMAGE_PART_TOKEN_COST  # nosec


def test_file_data_part_also_costs_an_image_price() -> None:
    part = types.Part(
        file_data=types.FileData(mime_type="image/png", file_uri="gs://bucket/x.png")
    )
    assert count_tokens(part) >= IMAGE_PART_TOKEN_COST  # nosec


def test_image_part_count_is_independent_of_payload_size() -> None:
    small = types.Part(
        inline_data=types.Blob(mime_type="image/png", data=b"\x00" * 100)
    )
    large = types.Part(
        inline_data=types.Blob(mime_type="image/png", data=b"\x00" * 2_000_000)
    )
    assert count_tokens(small) == count_tokens(large)  # nosec


# ---------------------------------------------------------------------------
# Dimension-based image pricing
#
# The provider bills images at roughly (width x height) / 750 tokens after
# downscaling past a 1568px long edge / ~1.15 MP.  A flat per-image cost
# systematically misprices every screenshot; the header bytes carry the real
# dimensions, so use them.
# ---------------------------------------------------------------------------


def _png_header(width: int, height: int) -> bytes:
    """A minimal PNG signature + IHDR dimensions (no valid image body needed)."""
    import struct

    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\x0dIHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x02\x00\x00\x00"
        + b"\x00" * 32
    )


def test_image_part_uses_real_dimensions_when_header_parses() -> None:
    """800x600 = 480,000 px -> ceil(480000 / 750) = 640 tokens + framing."""
    part = types.Part(
        inline_data=types.Blob(mime_type="image/png", data=_png_header(800, 600))
    )
    tokens = count_tokens(part)
    assert tokens == 640 + 8  # nosec — 640 image + PART_FRAMING_TOKEN_COST


def test_oversized_screenshot_is_downscaled_before_pricing() -> None:
    """A 3000x2000 shot downscales under 1568px/1.15MP -> at most ~1600 tokens."""
    part = types.Part(
        inline_data=types.Blob(mime_type="image/png", data=_png_header(3000, 2000))
    )
    tokens = count_tokens(part)
    assert 8 < tokens <= IMAGE_PART_TOKEN_COST + 8  # nosec


def test_larger_images_cost_more_than_smaller_ones() -> None:
    small = types.Part(
        inline_data=types.Blob(mime_type="image/png", data=_png_header(400, 300))
    )
    large = types.Part(
        inline_data=types.Blob(mime_type="image/png", data=_png_header(1200, 900))
    )
    assert count_tokens(large) > count_tokens(small)  # nosec


def test_unparseable_image_bytes_fall_back_to_flat_cost() -> None:
    """Zero-dimension or truncated headers must not crash or count as zero."""
    part = types.Part(
        inline_data=types.Blob(
            mime_type="image/png", data=b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        )
    )
    assert count_tokens(part) == IMAGE_PART_TOKEN_COST + 8  # nosec


def test_content_counts_its_parts() -> None:
    content = types.Content(
        role="user",
        parts=[types.Part(text="alpha beta gamma"), types.Part(text="delta epsilon")],
    )
    parts_total = sum(count_tokens(p) for p in content.parts or [])
    assert count_tokens(content) >= parts_total  # nosec


def test_tool_declarations_are_countable() -> None:
    """The budget check counts config.tools; it must not measure as zero."""
    tool = types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name="read_text_file",
                description="Read a UTF-8 text file from the session workspace.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "file_path": types.Schema(
                            type=types.Type.STRING, description="Absolute path."
                        )
                    },
                ),
            )
        ]
    )
    assert count_tokens([tool]) > 0  # nosec


def test_empty_and_none_inputs_are_free() -> None:
    assert count_tokens(None) == 0  # nosec
    assert count_tokens("") == 0  # nosec
    assert count_tokens([]) == 0  # nosec
