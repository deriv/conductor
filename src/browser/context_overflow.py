"""Context overflow detection and handling utilities.

This module implements OpenClaw's context overflow detection and recovery
strategies, including error pattern matching and automatic intervention.
"""

import re

from src.logging import get_logger

logger = get_logger(__name__)


def is_context_overflow_error(error_message: str | None) -> bool:
    """Detect if an error indicates context window overflow.

    Matches OpenClaw's isContextOverflowError implementation.
    Checks for various provider-specific error messages that indicate
    the context window has been exceeded.

    Args:
        error_message: Error message string to check

    Returns:
        True if error indicates context overflow

    """
    if not error_message:
        return False

    lower = error_message.lower()

    # Compound pattern checks (matching OpenClaw)
    has_request_size_exceeds = "request size exceeds" in lower
    has_context_window = (
        "context window" in lower
        or "context length" in lower
        or "maximum context length" in lower
    )

    return (
        "request_too_large" in lower
        or "request exceeds the maximum size" in lower
        or "context length exceeded" in lower
        or "maximum context length" in lower
        or "prompt is too long" in lower
        or "exceeds model context window" in lower
        or (has_request_size_exceeds and has_context_window)
        or "context overflow" in lower
        or ("413" in lower and "too large" in lower)
        # Anthropic's own phrasing when input + reserved output overflow the
        # window.  Reaches us verbatim on the direct SDK path.
        or "exceed context limit" in lower
        or "input length and `max_tokens` exceed context limit" in lower
    )


# Regex patterns for context overflow detection (matching OpenClaw)
CONTEXT_WINDOW_TOO_SMALL_RE = re.compile(
    r"context window.*(too small|minimum is)", re.IGNORECASE
)
CONTEXT_OVERFLOW_HINT_RE = re.compile(
    r"context.*overflow|context window.*(too (?:large|long)|exceed|over|limit|max(?:imum)?|requested|sent|tokens)|(?:prompt|request|input).*(too (?:large|long)|exceed|over|limit|max(?:imum)?)",
    re.IGNORECASE,
)


def is_likely_context_overflow_error(error_message: str | None) -> bool:
    """Detect probable context overflow using broader heuristics.

    Matches OpenClaw's isLikelyContextOverflowError implementation.
    Uses regex patterns to catch additional overflow-related errors.

    Args:
        error_message: Error message string to check

    Returns:
        True if error likely indicates context overflow

    """
    if not error_message:
        return False

    # Exclude "context window too small" errors
    if CONTEXT_WINDOW_TOO_SMALL_RE.search(error_message):
        return False

    # First check strict patterns
    if is_context_overflow_error(error_message):
        return True

    # Then check broader heuristic patterns
    return bool(CONTEXT_OVERFLOW_HINT_RE.search(error_message))


def is_compaction_failure_error(error_message: str | None) -> bool:
    """Check if error indicates compaction/summarization failed.

    Matches OpenClaw's isCompactionFailureError implementation.

    Args:
        error_message: Error message to check

    Returns:
        True if compaction failure detected

    """
    if not error_message:
        return False

    # Must be a context overflow error first
    if not is_context_overflow_error(error_message):
        return False

    lower = error_message.lower()
    return (
        "summarization failed" in lower
        or "auto-compaction" in lower
        or "compaction failed" in lower
        or "compaction" in lower
    )


class ContextWindowTooSmallError(Exception):
    """Raised when context window is too small for operation."""

    pass


class ContextOverflowError(Exception):
    """Raised when context window is exceeded."""

    pass


class CompactionFailureError(Exception):
    """Raised when context compaction/summarization fails."""

    pass


def extract_context_info(error_message: str) -> dict[str, int | None]:
    """Extract context size information from error message.

    Attempts to parse token counts and limits from error messages.

    Args:
        error_message: Error message string

    Returns:
        Dict with 'current', 'limit', 'exceeded_by' fields (may be None)

    """
    info: dict[str, int | None] = {
        "current": None,
        "limit": None,
        "exceeded_by": None,
    }

    # Try to extract token counts
    # Pattern: "X tokens" or "X / Y tokens" or "X out of Y"
    token_pattern = r"(\d+)\s*(?:out of|/|of)\s*(\d+)\s*tokens?"  # nosec
    match = re.search(token_pattern, error_message, re.IGNORECASE)
    if match:
        info["current"] = int(match.group(1))
        info["limit"] = int(match.group(2))
        info["exceeded_by"] = max(0, info["current"] - info["limit"])

    # Alternative pattern: "limit of X tokens"
    if info["limit"] is None:
        limit_pattern = r"limit(?:\s+of)?\s+(\d+)\s*tokens?"
        match = re.search(limit_pattern, error_message, re.IGNORECASE)
        if match:
            info["limit"] = int(match.group(1))

    # Pattern: "exceeded by X tokens"
    if info["exceeded_by"] is None:
        exceed_pattern = r"exceeded\s+by\s+(\d+)\s*tokens?"
        match = re.search(exceed_pattern, error_message, re.IGNORECASE)
        if match:
            info["exceeded_by"] = int(match.group(1))

    return info


def create_overflow_notification(
    error_message: str,
    attempted_compaction: bool = False,
    session_reset: bool = False,
) -> str:
    """Create user-friendly notification for context overflow.

    Args:
        error_message: Original error message
        attempted_compaction: Whether compaction was attempted
        session_reset: Whether session was reset

    Returns:
        User-friendly error message

    """
    context_info = extract_context_info(error_message)

    if session_reset:
        msg = "⚠️ Context limit exceeded. I've reset our conversation to start fresh - please try again.\n\n"
        msg += "To prevent this, you can:\n"
        msg += "- Use smaller screenshots or text outputs\n"
        msg += "- Limit the number of tool calls in a single turn\n"
        msg += "- Configure a larger model with bigger context window\n"

        if context_info["limit"]:
            msg += f"\nContext limit: {context_info['limit']:,} tokens"

        return msg

    if attempted_compaction:
        msg = "⚠️ Context limit exceeded. Attempted to compress history but still not enough space.\n\n"
    else:
        msg = "⚠️ Context limit exceeded.\n\n"

    if context_info["current"] and context_info["limit"]:
        msg += f"Current: {context_info['current']:,} tokens\n"
        msg += f"Limit: {context_info['limit']:,} tokens\n"
        if context_info["exceeded_by"]:
            msg += f"Exceeded by: {context_info['exceeded_by']:,} tokens\n\n"
    elif context_info["limit"]:
        msg += f"Context limit: {context_info['limit']:,} tokens\n\n"

    msg += "Suggestions:\n"
    msg += "- Start a new conversation\n"
    msg += "- Use more concise queries\n"
    msg += "- Avoid requesting full-page screenshots when possible\n"

    return msg


def estimate_tokens(text: str, chars_per_token: int = 4) -> int:
    """Estimate token count for text.

    Uses simple character-based heuristic (4 chars per token is typical
    for English text with GPT-style tokenizers).

    Args:
        text: Input text
        chars_per_token: Average characters per token

    Returns:
        Estimated token count

    """
    return len(text) // chars_per_token


def estimate_message_tokens(message: dict, chars_per_token: int = 4) -> int:
    """Estimate tokens for a message.

    Args:
        message: Message dict with role and content
        chars_per_token: Average characters per token

    Returns:
        Estimated token count

    """
    tokens = 0

    # Role overhead (approximately)
    tokens += 4

    content = message.get("content", "")

    # Text content
    if isinstance(content, str):
        tokens += estimate_tokens(content, chars_per_token)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    text = block.get("text", "")
                    tokens += estimate_tokens(text, chars_per_token)
                elif block.get("type") == "image":
                    # Images cost roughly 8000 tokens
                    tokens += 8000
                elif block.get("type") == "tool_use":
                    # Tool calls have some overhead
                    tokens += 50
                    # Add arguments if present
                    args = block.get("input", {})
                    if args:
                        import json

                        tokens += estimate_tokens(json.dumps(args), chars_per_token)
                elif block.get("type") == "tool_result":
                    # Tool results
                    result_content = block.get("content", "")
                    if isinstance(result_content, str):
                        tokens += estimate_tokens(result_content, chars_per_token)
                    elif isinstance(result_content, list):
                        for item in result_content:
                            if isinstance(item, dict):
                                if item.get("type") == "text":
                                    tokens += estimate_tokens(
                                        item.get("text", ""), chars_per_token
                                    )
                                elif item.get("type") == "image":
                                    tokens += 8000

    return tokens


def estimate_messages_tokens(messages: list[dict], chars_per_token: int = 4) -> int:
    """Estimate total tokens for a list of messages.

    Args:
        messages: List of message dicts
        chars_per_token: Average characters per token

    Returns:
        Total estimated token count

    """
    return sum(estimate_message_tokens(msg, chars_per_token) for msg in messages)
