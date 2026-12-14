"""Centralized log sanitization utilities."""

import hashlib
import re
from urllib.parse import urlparse

SENSITIVE_KEYWORDS = [
    "token",
    "password",
    "secret",
    "key",
    "pat",
    "api_key",
    "apikey",
    "pass",
]


def sanitize_message_for_logging(message: str) -> str:
    """Remove sensitive data from log messages.

    Args:
        message: The message to sanitize

    Returns:
        Sanitized message safe for logging

    """
    if not message:
        return message

    # Redact URLs with credentials first to avoid email regex conflicts
    message = re.sub(r"(https?://)[^:]+:[^@]+@", r"\1[REDACTED]:[REDACTED]@", message)

    # Redact email addresses (PII). Run after URL-credential redaction so the
    # already-redacted "[REDACTED]:[REDACTED]@host" segment isn't re-matched
    # (its local part ends in "]", which the email pattern excludes).
    message = re.sub(
        r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
        "[EMAIL_REDACTED]",
        message,
    )

    # Redact xoxb/xoxp Slack tokens (more lenient pattern)
    message = re.sub(
        r"xox[bpoa][-0-9a-zA-Z]+",
        "xox[REDACTED]",
        message,
    )

    # Redact bearer tokens
    message = re.sub(
        r"Bearer\s+[^\s]+", "Bearer [REDACTED]", message, flags=re.IGNORECASE
    )

    # Redact credit card numbers (basic pattern)
    message = re.sub(
        r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b", "[CARD_REDACTED]", message
    )

    # Redact phone numbers (basic pattern)
    message = re.sub(r"\b\d{3}[-.]?\d{3}[-.]?\d{4}\b", "[PHONE_REDACTED]", message)

    # Redact SSN-like patterns
    message = re.sub(r"\b\d{3}-\d{2}-\d{4}\b", "[SSN_REDACTED]", message)

    # Redact keywords - match full identifier containing the keyword
    for keyword in SENSITIVE_KEYWORDS:
        # Pattern 1: identifier containing keyword followed by = or : with optional spaces
        # Use negative lookahead to avoid matching if value is already redacted
        # Match the full identifier (letters, numbers, underscores)
        message = re.sub(
            rf"([a-zA-Z_][a-zA-Z0-9_]*{keyword}[a-zA-Z0-9_]*)(\s*[:=]\s*)(?!xox\[REDACTED\]|Bearer\s+\[REDACTED\]|\[.*?REDACTED\])([^\s\[\].,;!?'\"]+)",
            r"\1=[REDACTED]",
            message,
            flags=re.IGNORECASE,
        )
        # Also match if keyword is at the start of identifier (but not standalone keyword in assignment context)
        message = re.sub(
            rf"({keyword}[a-zA-Z0-9_]+)(\s*[:=]\s*)(?!xox\[REDACTED\]|Bearer\s+\[REDACTED\]|\[.*?REDACTED\])([^\s\[\].,;!?'\"]+)",
            r"\1=[REDACTED]",
            message,
            flags=re.IGNORECASE,
        )
        # Match exact keyword with assignment operator, but skip if value starts with xox (already handled)
        message = re.sub(
            rf"(?<![a-zA-Z0-9_])({keyword})(\s*[:=]\s*)(?!xox\[REDACTED\])(?!xox[-0-9a-zA-Z])([^\s\[\].,;!?'\"]+)",
            r"\1=[REDACTED]",
            message,
            flags=re.IGNORECASE,
        )
        # Pattern 2: keyword followed by "is" or "was" and a value starting with the keyword
        # This handles cases like "password was 'password123'"
        message = re.sub(
            rf"(?<![a-zA-Z0-9_])({keyword})\s+(?:is|was)\s+['\"]?([^\s\[\].,;!?'\"]+)['\"]?",
            r"\1=[REDACTED]",
            message,
            flags=re.IGNORECASE,
        )

    return message


def sanitize_command_for_logging(command: list[str]) -> str:
    """Sanitize command list for logging by redacting sensitive information.

    Args:
        command: The command list to sanitize

    Returns:
        Sanitized command string safe for logging

    """
    sanitized = []
    redact_next = False

    for part in command:
        if redact_next:
            sanitized.append("[REDACTED]")
            redact_next = False
            continue

        # Redact values after these flags
        if part in [
            "--token",
            "--password",
            "--secret",
            "--key",
            "-p",
            "--pat",
            "--extra-headers",
        ]:
            sanitized.append(part)
            redact_next = True
            continue
        if part.startswith("--extra-headers=") or part.startswith(
            "--collect.settings.extraHeaders="
        ):
            flag, _, _value = part.partition("=")
            sanitized.append(f"{flag}=[REDACTED]")
            continue

        # Redact environment variable assignments
        if "=" in part:
            key, _ = part.split("=", 1)
            if any(sensitive in key.lower() for sensitive in SENSITIVE_KEYWORDS):
                sanitized.append(f"{key}=[REDACTED]")
                continue

        # Redact URLs with credentials
        if "://" in part and "@" in part:
            try:
                parsed = urlparse(part)
                if parsed.username or parsed.password:
                    sanitized_url = f"{parsed.scheme}://[REDACTED]:[REDACTED]@{parsed.hostname}{parsed.path}"
                    if parsed.port:
                        sanitized_url = f"{parsed.scheme}://[REDACTED]:[REDACTED]@{parsed.hostname}:{parsed.port}{parsed.path}"
                    sanitized.append(sanitized_url)
                    continue
            except ValueError:
                pass

        sanitized.append(part)

    return " ".join(sanitized)


def sanitize_payload_for_logging(
    payload: dict | list | str | int | None,
) -> dict | list | str | int | None:
    """Sanitize a payload for logging.

    Args:
        payload: The payload to sanitize

    Returns:
        Sanitized payload safe for logging

    """
    if not isinstance(payload, dict):
        return payload

    sanitized = {}
    sensitive_keys = {
        "token",
        "password",
        "secret",
        "key",
        "api_key",
        "apikey",
        "pat",
        "authorization",
        "auth",
        "credentials",
        "credential",
        "pass",
    }

    for key, value in payload.items():
        key_lower = key.lower()

        # Check if key contains sensitive information
        contains_sensitive = any(sensitive in key_lower for sensitive in sensitive_keys)

        if contains_sensitive and isinstance(value, dict):
            # If it's a dict with a sensitive key name, recurse into it
            # (e.g., "auth": {...} or "credentials": {...})
            sanitized[key] = sanitize_payload_for_logging(value)
        elif contains_sensitive:
            # If it's a sensitive key but not a dict, redact it
            sanitized[key] = "[REDACTED]"
        elif isinstance(value, dict):
            sanitized[key] = sanitize_payload_for_logging(value)
        elif isinstance(value, list):
            sanitized_list = []
            for item in value:
                if isinstance(item, dict):
                    sanitized_list.append(sanitize_payload_for_logging(item))
                elif isinstance(item, str):
                    sanitized_list.append(sanitize_message_for_logging(item))
                else:
                    sanitized_list.append(item)
            sanitized[key] = sanitized_list
        elif isinstance(value, str):
            sanitized[key] = sanitize_message_for_logging(value)
        else:
            sanitized[key] = value

    return sanitized


_API_KEY_PATTERN = re.compile(r"\bsk-[A-Za-z0-9_-]{10,}\b")


def sanitize_error_for_logging(exc: BaseException, max_length: int = 500) -> str:
    """Return a truncated, credential-redacted rendering of an exception.

    Provider SDKs (LiteLLM, Anthropic, OpenAI) sometimes embed API keys or
    bearer tokens in exception messages (``AuthenticationError: Invalid API
    key: sk-ant-...``); unsanitized, those strings flow straight into log
    backends (CWE-532). Applies bare ``sk-...`` key redaction plus the full
    :func:`sanitize_message_for_logging` pass, then truncates.
    """
    text = _API_KEY_PATTERN.sub("[REDACTED]", str(exc))
    return sanitize_message_for_logging(text)[:max_length]


def hash_pii(value: str | None) -> str:
    """Return a short, deterministic pseudonym for PII values (e.g. email).

    The output is a 10-character hex prefix of SHA-256 so log entries can be
    correlated across a session without revealing the original value.
    ``None`` or empty strings are returned as ``"<anonymous>"``.

    Example::

        hash_pii("alice@example.com")  # -> "u:2a3f8d91b7"

    The ``u:`` prefix makes it obvious in logs that this is a hashed identity.
    """
    if not value:
        return "<anonymous>"
    digest = hashlib.sha256(value.encode("utf-8"), usedforsecurity=False).hexdigest()
    return f"u:{digest[:10]}"


def sanitize_user_query_for_logging(query: str, max_length: int = 500) -> str:
    """Sanitize and truncate user query for logging.

    Args:
        query: The user query to sanitize
        max_length: Maximum length of the query to log

    Returns:
        Sanitized and truncated query

    """
    sanitized = sanitize_message_for_logging(query)

    if len(sanitized) > max_length:
        sanitized = sanitized[:max_length] + "... [TRUNCATED]"

    return sanitized
