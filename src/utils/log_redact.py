"""Redact secrets from tool-arg dicts before they are written to logs."""

from __future__ import annotations

import re
from typing import Any

# YAML / dotenv-style assignment lines commonly embedded in write_file content.
# TestMu Playwright SDK uses ``user`` / ``accessKey``; leftover Automate yml
# used ``userName``. Put ``user[_-]?name`` before bare ``user`` so the longer
# key wins.
_CREDENTIAL_LINE_RE = re.compile(
    r"(?im)^(\s*(?:access[_-]?key|user[_-]?name|user|"
    r"password|secret|api[_-]?key|token|authorization)\s*[:=]\s*)(.+?)\s*$"
)


def redact_credential_text(value: str) -> str:
    """Replace credential values in YAML/dotenv-like assignment lines."""
    return _CREDENTIAL_LINE_RE.sub(r"\1<redacted>", value)


def redact_tool_args(
    tool_args: dict[str, Any],
    *,
    sensitive_keys: frozenset[str],
) -> dict[str, Any]:
    """Return a copy of *tool_args* safe for structured logging."""
    redacted: dict[str, Any] = {}
    for key, value in tool_args.items():
        if key.lower() in sensitive_keys:
            redacted[key] = "<redacted>"
        elif key == "env_vars" and isinstance(value, dict):
            redacted[key] = dict.fromkeys(value, "<redacted>")
        elif isinstance(value, str):
            redacted[key] = redact_credential_text(value)
        elif isinstance(value, list):
            redacted[key] = [
                redact_credential_text(item) if isinstance(item, str) else item
                for item in value
            ]
        else:
            redacted[key] = value
    return redacted
