"""Tool: get inbox (Mailisk)."""

import html as html_lib
import re
from typing import Any

from src.config.settings import settings
from src.logging import get_logger

from .mailisk_client import (
    _validate_local_part,
    _validate_namespace,
    parse_mailisk_namespace_from_email,
)
from .mailisk_client import (
    get_inbox as client_get_inbox,
)

logger = get_logger(__name__)

_BODY_CHAR_LIMIT = 2000


def _html_to_plain(html: str) -> str:
    """Strip HTML tags, decode HTML entities, and normalise whitespace."""
    if not html or not html.strip():
        return ""
    # Decode HTML entities first (&nbsp; &#160; &amp; etc.) so they don't
    # appear as literal entity strings after tag removal.
    text = html_lib.unescape(html)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _extract_email_content(raw_text: str) -> str:
    """Return the raw email body text, truncated to _BODY_CHAR_LIMIT characters.

    Returning raw text directly (instead of an intermediate LLM extraction pass)
    avoids silently losing OTP codes when the summarisation model produces a
    non-empty but code-less summary — which bypasses the empty-string fallback
    and causes the agent to report that no OTP is present.
    """
    if not raw_text or not raw_text.strip():
        return ""
    text = raw_text.strip()
    if len(text) <= _BODY_CHAR_LIMIT:
        return text
    return text[:_BODY_CHAR_LIMIT] + " [truncated]"


GET_INBOX_SCHEMA = {
    "type": "object",
    "properties": {
        "email": {
            "type": "string",
            "description": "Full Mailisk email address (e.g. user@agents.mailisk.net). If provided, namespace is derived from the domain and to_addr_prefix from the local part. Optional if namespace is provided.",
        },
        "namespace": {
            "type": "string",
            "description": "Mailisk namespace (subdomain before .mailisk.net). For user@agents.mailisk.net use 'agents'. Optional if email is provided.",
        },
        "limit": {
            "type": "number",
            "description": "Max number of emails to return (1-20). Default 10.",
            "default": 10,
        },
        "offset": {
            "type": "number",
            "description": "Number of emails to skip (pagination). Default 0.",
            "default": 0,
        },
        "to_addr_prefix": {
            "type": "string",
            "description": "Filter by 'to' address starting with this prefix.",
        },
        "from_addr_includes": {
            "type": "string",
            "description": "Filter by 'from' address containing this string.",
        },
        "subject_includes": {
            "type": "string",
            "description": "Filter by subject containing this string (case-insensitive).",
        },
        "wait": {
            "type": "boolean",
            "description": "If true, wait until at least one email arrives before returning. Default false.",
            "default": False,
        },
    },
    "required": [],
}


def get_inbox_tool(
    email: str | None = None,
    namespace: str | None = None,
    limit: int = 10,
    offset: int = 0,
    to_addr_prefix: str | None = None,
    from_addr_includes: str | None = None,
    subject_includes: str | None = None,
    wait: bool = False,
) -> dict[str, Any]:
    """Read inbox for a Mailisk namespace and return slim email objects.

    Each email in the response is reduced to {subject, content} where content
    is LLM-extracted from the plain-text body.

    Args:
        email: Full Mailisk address (e.g. user@agents.mailisk.net). Derives namespace
            and optionally to_addr_prefix from the local part. Optional if namespace is provided.
        namespace: Mailisk namespace (subdomain before .mailisk.net). Optional if email is set.
        limit: Max emails to return (1-20). Default 10.
        offset: Number of emails to skip (pagination). Default 0.
        to_addr_prefix: Filter by recipient address starting with this prefix.
        from_addr_includes: Filter by sender address containing this string.
        subject_includes: Filter by subject containing this string (case-insensitive).
        wait: If true, wait until at least one matching email arrives. Default false.

    Returns:
        Dict with:
        - total_count (int): Total number of emails matching the query.
        - options (dict): Request options (limit, offset) as returned by the API.
        - result (list): Emails, newest first. result[0] is the latest/most recent email.
          Each item is a dict with subject (str) and content (str; raw body text).

    """
    derived_to_addr_prefix: str | None = None

    if namespace:
        namespace = _validate_namespace(namespace)
    elif email:
        parsed = parse_mailisk_namespace_from_email(email)
        if not parsed:
            raise ValueError(
                f"Invalid Mailisk email: '{email}'. "
                "Use an address like user@agents.mailisk.net (domain must be *.mailisk.net)."
            )
        local_part, namespace = parsed
        namespace = _validate_namespace(namespace)
        if to_addr_prefix is None:
            derived_to_addr_prefix = _validate_local_part(local_part)
    else:
        raise ValueError("Either 'namespace' or 'email' is required")

    api_key = settings.MAILISK_API_KEY
    if not api_key or not api_key.strip():
        raise ValueError(
            "MAILISK_API_KEY is not set. Set it in .env or get an API key from https://mailisk.com/dashboard/apikeys"
        )
    base_url = (settings.MAILISK_BASE_URL or "").strip() or "https://api.mailisk.com"

    limit = max(1, min(20, limit))
    offset = max(0, offset)
    resolved_to_addr_prefix = to_addr_prefix or derived_to_addr_prefix

    result = client_get_inbox(
        api_key=api_key,
        base_url=base_url,
        namespace=namespace,
        limit=limit,
        offset=offset,
        to_addr_prefix=resolved_to_addr_prefix,
        from_addr_includes=from_addr_includes,
        subject_includes=subject_includes,
        wait=wait,
    )

    processed = []
    for email in result.get("data", []):
        raw_body = email.get("text") or ""
        if not raw_body and email.get("html"):
            raw_body = _html_to_plain(email.get("html", ""))
        processed.append(
            {
                "subject": email.get("subject", ""),
                "content": _extract_email_content(raw_body),
            }
        )

    result.pop("data", None)
    result["result"] = processed

    return result
