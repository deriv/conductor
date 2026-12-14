"""Shared file-system utility helpers."""

import json

from src.logging import get_logger

logger = get_logger(__name__)


def beautify_if_json(content: str) -> str:
    """Attempt to parse and beautify JSON content."""
    try:
        data = json.loads(content)
        return json.dumps(data, indent=2, sort_keys=False, ensure_ascii=False)
    except (json.JSONDecodeError, TypeError):
        logger.debug("content_was_not_valid_json_saving_raw")
        return content
