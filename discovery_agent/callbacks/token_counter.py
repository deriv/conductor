"""Shared token counting utility for Web Quality Automation Engineer callbacks."""

import json
import re
from typing import Any

import tiktoken
from google.genai import types
from pydantic import BaseModel

from src.callbacks.context_manager import image_part_token_cost
from src.logging import get_logger

logger = get_logger(__name__)

# Pre-compiled pattern to detect base64 image structures in text
_BASE64_PATTERN = re.compile(
    r'\{\s*"type"\s*:\s*"image"\s*,\s*"source"\s*:\s*\{\s*"type"\s*:\s*"base64"\s*,'
    r'\s*"media_type"\s*:\s*"[^"]+"\s*,\s*"data"\s*:\s*"([^"]+)"\s*\}\s*\}',
    re.DOTALL,
)


def _json_for_token_count(data: Any) -> str:  # noqa: ANN401
    """Serialize *data* to JSON for token counting (best-effort)."""

    def _default(obj: Any) -> Any:  # noqa: ANN401
        if isinstance(obj, BaseModel):
            return obj.model_dump()
        return str(obj)

    return json.dumps(data, indent=2, default=_default)


def _count_tokens(data: Any, model: str = "cl100k_base") -> int:  # noqa: ANN401
    """Recursively count tokens in request data.

    Properly handles all types of content including:
    - Text strings
    - Part objects (text, function_call, function_response)
    - Content objects with multiple parts
    - Lists of any of the above
    - Dictionaries (from function calls/responses)

    IMPORTANT: Excludes base64 image data from token counting to prevent
    false context overflow detection.
    """
    if not data:
        return 0

    # Use cl100k_base encoding (more accurate for modern models)
    encoding = tiktoken.get_encoding(model)

    def count_text(text: str) -> int:
        """Count tokens in a text string with safety factor.

        Excludes base64 image data from counting.
        """
        if not text:
            return 0

        # Check if this text contains base64 image data - exclude it from counting
        match = _BASE64_PATTERN.search(text)

        if match:
            # Found base64 image - remove it from text before counting
            text_without_base64 = text[: match.start()] + text[match.end() :]
            logger.debug("tokencounter_excluding_base64_image_data_from_token_count")
            # Only count the text without base64
            if not text_without_base64.strip():
                return 0
            return int(len(encoding.encode(text_without_base64)) * 1.2)

        # Apply 1.2x safety factor for Claude tokenization differences
        return int(len(encoding.encode(text)) * 1.2)

    # Handle strings
    if isinstance(data, str):
        return count_text(data)

    # ``types.Part`` and ``types.Content`` must be matched BEFORE the generic
    # BaseModel branch — both are pydantic models, so the reverse order makes
    # their branches dead code and routes every part through model_dump() →
    # indented JSON.  That inflates plain text by every unset field and, far
    # worse, stringifies raw inline_data image bytes into the count.
    if isinstance(data, types.Part):
        total = 0

        # Check if this is an inline_data image part - price it like the
        # provider does (dimensions from the header when they parse, flat
        # fallback otherwise) instead of a fixed guess or, worse, its bytes.
        if hasattr(data, "inline_data") and data.inline_data:
            logger.debug("tokencounter_found_inline_data_image_using_image_cost")
            return image_part_token_cost(getattr(data.inline_data, "data", None))

        # Count text field
        if hasattr(data, "text") and data.text:
            total += count_text(data.text)
        # Count function_call
        if hasattr(data, "function_call") and data.function_call:
            fc = data.function_call
            if hasattr(fc, "name") and fc.name:
                total += count_text(fc.name)
            if hasattr(fc, "args") and fc.args:
                total += _count_tokens(fc.args, model)
        # Count function_response
        if hasattr(data, "function_response") and data.function_response:
            fr = data.function_response
            if hasattr(fr, "name") and fr.name:
                total += count_text(fr.name)
            if hasattr(fr, "response") and fr.response:
                total += _count_tokens(fr.response, model)
        return total

    # Handle Content objects
    if isinstance(data, types.Content):
        total = 0
        # Count role
        if hasattr(data, "role") and data.role:
            total += count_text(str(data.role))
        # Count parts
        if hasattr(data, "parts") and data.parts:
            total += _count_tokens(data.parts, model)
        return total

    if isinstance(data, BaseModel):
        return _count_tokens(data.model_dump(exclude_none=True), model)

    # Handle dictionary (from function_call args or function_response)
    if isinstance(data, dict):
        # Special handling: if this is an image source dict, exclude base64 data
        if data.get("type") == "image" and isinstance(data.get("source"), dict):
            source = data["source"]
            if source.get("type") == "base64" and "data" in source:
                logger.debug(
                    "tokencounter_excluding_base64_image_dict_from_token_count"
                )
                # Price by real dimensions when the header parses — never by
                # the base64 payload size.
                return image_part_token_cost(source["data"])

        return count_text(_json_for_token_count(data))

    # Handle lists
    if isinstance(data, list):
        return sum(_count_tokens(item, model) for item in data)

    # Fallback: convert to string
    return count_text(str(data))
