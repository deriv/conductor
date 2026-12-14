"""Log sanitization utilities for Slack bot.

This module provides backward-compatible wrappers around the centralized
sanitization functions in src.logging.sanitizer.
"""

# Import from centralized sanitizer module
import re
from typing import Any

from src.logging.sanitizer import (
    sanitize_message_for_logging,
    sanitize_payload_for_logging,
    sanitize_user_query_for_logging,
)


# Backward-compatible wrapper functions
def sanitize_for_logging(message: str) -> str:
    """Remove sensitive data from log messages.

    This is a backward-compatible wrapper around sanitize_message_for_logging.

    Args:
        message: The message to sanitize

    Returns:
        Sanitized message safe for logging

    """
    return sanitize_message_for_logging(message)


def sanitize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Sanitize a payload dictionary for logging.

    This is a backward-compatible wrapper around sanitize_payload_for_logging.

    Args:
        payload: The payload dictionary to sanitize

    Returns:
        Sanitized payload safe for logging

    """
    return sanitize_payload_for_logging(payload)


def sanitize_user_query(query: str, max_length: int = 500) -> str:
    """Sanitize and truncate user query for logging.

    This is a backward-compatible wrapper around sanitize_user_query_for_logging.

    Args:
        query: The user query to sanitize
        max_length: Maximum length of the query to log

    Returns:
        Sanitized and truncated query

    """
    return sanitize_user_query_for_logging(query, max_length)


def sanitize_table_content(table_text: str) -> str:
    """Sanitize table content before sending to AI model.

    Removes potential security threats like SQL injection patterns,
    script tags, and sensitive data patterns while preserving the
    table structure and legitimate content.

    This is used for actual data sent to the model, not just logging.

    Args:
        table_text: The extracted table text to sanitize

    Returns:
        Sanitized table text safe to send to AI model

    """
    if not table_text:
        return table_text

    sanitized = table_text

    # Remove SQL injection patterns (common attack vectors)
    # Remove SQL comments
    sanitized = re.sub(r"--[^\n]*", "", sanitized)
    sanitized = re.sub(r"/\*.*?\*/", "", sanitized, flags=re.DOTALL)

    # Remove dangerous SQL keywords in suspicious contexts
    # (e.g., DROP TABLE, DELETE FROM, EXEC, etc.)
    dangerous_sql_patterns = [
        r"\bDROP\s+TABLE\b",
        r"\bDROP\s+DATABASE\b",
        r"\bDELETE\s+FROM\b",
        r"\bTRUNCATE\s+TABLE\b",
        r"\bEXEC\s*\(",
        r"\bEXECUTE\s*\(",
        r"\bUNION\s+SELECT\b",
        r"\bUNION\s+ALL\s+SELECT\b",
        r"\bINSERT\s+INTO\b",
        r"\bUPDATE\s+\w+\s+SET\b",
        r"\bALTER\s+TABLE\b",
        r"\bCREATE\s+TABLE\b",
        r"\bGRANT\s+",
        r"\bREVOKE\s+",
        r"\bSHUTDOWN\b",
        r"\bxp_cmdshell\b",
        r"\bsp_executesql\b",
        r";\s*DROP\b",
        r";\s*DELETE\b",
        r"'\s*OR\s+'1'\s*=\s*'1",
        r"'\s*OR\s+1\s*=\s*1",
        r"--\s*$",
    ]
    for pattern in dangerous_sql_patterns:
        sanitized = re.sub(pattern, "[REMOVED]", sanitized, flags=re.IGNORECASE)

    # Remove script tags and JavaScript
    sanitized = re.sub(
        r"<script[^>]*>.*?</script>",
        "[REMOVED]",
        sanitized,
        flags=re.IGNORECASE | re.DOTALL,
    )
    sanitized = re.sub(r"javascript:", "[REMOVED]", sanitized, flags=re.IGNORECASE)
    sanitized = re.sub(
        r"on\w+\s*=", "[REMOVED]=", sanitized, flags=re.IGNORECASE
    )  # onclick, onerror, etc.

    # Remove potentially dangerous HTML tags
    sanitized = re.sub(
        r"<iframe[^>]*>.*?</iframe>",
        "[REMOVED]",
        sanitized,
        flags=re.IGNORECASE | re.DOTALL,
    )
    sanitized = re.sub(
        r"<object[^>]*>.*?</object>",
        "[REMOVED]",
        sanitized,
        flags=re.IGNORECASE | re.DOTALL,
    )
    sanitized = re.sub(r"<embed[^>]*>", "[REMOVED]", sanitized, flags=re.IGNORECASE)

    # Remove command injection patterns
    # Remove shell command chaining
    sanitized = re.sub(
        r"[;&|`$]\s*(rm|curl|wget|nc|bash|sh|python|perl|ruby)\b",
        "[REMOVED]",
        sanitized,
        flags=re.IGNORECASE,
    )

    # Remove path traversal attempts
    sanitized = re.sub(r"\.\./", "[REMOVED]", sanitized)
    sanitized = re.sub(r"\.\.\\", "[REMOVED]", sanitized)

    # Redact sensitive data patterns (same as logging sanitizer)
    # Redact Slack tokens
    sanitized = re.sub(r"xox[bpoa][-0-9a-zA-Z]+", "xox[REDACTED]", sanitized)

    # Redact bearer tokens
    sanitized = re.sub(
        r"Bearer\s+[^\s]+", "Bearer [REDACTED]", sanitized, flags=re.IGNORECASE
    )

    # Redact credit card numbers
    sanitized = re.sub(
        r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b", "[CARD_REDACTED]", sanitized
    )

    # Redact SSN-like patterns
    sanitized = re.sub(r"\b\d{3}-\d{2}-\d{4}\b", "[SSN_REDACTED]", sanitized)

    # Redact common password/key patterns in table cells
    sensitive_keywords = ["password", "secret", "api_key", "apikey", "token", "key"]
    for keyword in sensitive_keywords:
        # If a cell contains "password: value" or "password=value", redact the value
        sanitized = re.sub(
            rf"({keyword}\s*[:=]\s*)([^\s\|]+)",
            r"\1[REDACTED]",
            sanitized,
            flags=re.IGNORECASE,
        )

    return sanitized
