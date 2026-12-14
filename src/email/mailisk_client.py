"""Mailisk API client for disposable email (create address, read inbox)."""

import re
from typing import Any

import httpx

# Namespace: lowercase letters, digits, hyphen only (Mailisk pattern)
NAMESPACE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$|^[a-z0-9]$")
# Local part: alphanumeric, hyphen, underscore, dot (RFC 5321)
LOCAL_PART_PATTERN = re.compile(r"^[a-zA-Z0-9._%+-]{1,64}$")

MAILISK_DOMAIN = "mailisk.net"
MAILISK_DOMAIN_SUFFIX = f".{MAILISK_DOMAIN}"
DEFAULT_TIMEOUT = 30.0

# Suggestion text for 403 (namespace/API key)
GET_INBOX_403_SUGGESTION = (
    "403 Forbidden: Check that the namespace matches the email domain "
    "(use the subdomain before .mailisk.net; e.g. for user@agents.mailisk.net use namespace 'agents'). "
    "Also verify MAILISK_API_KEY is valid and has access to this namespace."
)


def parse_mailisk_namespace_from_email(email: str) -> tuple[str, str] | None:
    """Parse a Mailisk email address into (local_part, namespace).

    Returns (local_part, namespace) if the domain is *.mailisk.net (e.g. agents.mailisk.net),
    else None. The returned namespace is the subdomain before .mailisk.net (e.g. 'agents').
    Does not validate local_part or namespace; caller should use _validate_local_part and
    _validate_namespace.
    """
    if not email or not isinstance(email, str):
        return None
    s = email.strip()
    if "@" not in s or s.count("@") != 1:
        return None
    local_part, domain = s.split("@", 1)
    if not local_part or not domain:
        return None
    domain_lower = domain.lower()
    if (
        not domain_lower.endswith(MAILISK_DOMAIN_SUFFIX)
        or domain_lower == MAILISK_DOMAIN_SUFFIX
    ):
        return None
    # e.g. agents.mailisk.net -> agents
    namespace = domain_lower[: -len(MAILISK_DOMAIN_SUFFIX)].strip()
    if not namespace or "." in namespace:
        return None
    return (local_part.strip(), namespace)


def _validate_namespace(namespace: str) -> str:
    """Validate and normalize namespace (lowercase)."""
    if not namespace or not isinstance(namespace, str):
        raise ValueError("namespace must be a non-empty string")
    n = namespace.strip().lower()
    if not NAMESPACE_PATTERN.match(n):
        raise ValueError(
            "namespace must contain only lowercase letters, digits, and hyphens, 1-64 chars"
        )
    return n


def _validate_local_part(prefix: str) -> str:
    """Validate local part of email address."""
    if not prefix or not isinstance(prefix, str):
        raise ValueError("email prefix must be a non-empty string")
    p = prefix.strip()
    if not LOCAL_PART_PATTERN.match(p):
        raise ValueError("email prefix may only contain letters, digits, and . _ % + -")
    return p


def list_namespaces(api_key: str, base_url: str) -> list[dict[str, Any]]:
    """List all namespaces for the API key. Requires valid MAILISK_API_KEY."""
    if not api_key or not api_key.strip():
        raise ValueError("MAILISK_API_KEY is required")
    url = f"{base_url.rstrip('/')}/api/namespaces"
    with httpx.Client(timeout=DEFAULT_TIMEOUT) as client:
        resp = client.get(
            url,
            headers={"X-Api-Key": api_key.strip()},
        )
        resp.raise_for_status()
        data = resp.json()
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return [n for n in items if isinstance(n, dict) and n.get("namespace")]


def get_inbox(
    api_key: str,
    base_url: str,
    namespace: str,
    *,
    limit: int = 10,
    offset: int = 0,
    to_addr_prefix: str | None = None,
    from_addr_includes: str | None = None,
    subject_includes: str | None = None,
    wait: bool = False,
) -> dict[str, Any]:
    """Fetch emails from a Mailisk namespace inbox."""
    if not api_key or not api_key.strip():
        raise ValueError("MAILISK_API_KEY is required")
    namespace = _validate_namespace(namespace)
    if not 1 <= limit <= 20:
        raise ValueError("limit must be between 1 and 20")
    if offset < 0:
        raise ValueError("offset must be >= 0")

    url = f"{base_url.rstrip('/')}/api/emails/{namespace}/inbox"
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if to_addr_prefix is not None and isinstance(to_addr_prefix, str):
        params["to_addr_prefix"] = to_addr_prefix.strip()[:200]
    if from_addr_includes is not None and isinstance(from_addr_includes, str):
        params["from_addr_includes"] = from_addr_includes.strip()[:200]
    if subject_includes is not None and isinstance(subject_includes, str):
        params["subject_includes"] = subject_includes.strip()[:500]
    if wait:
        params["wait"] = "true"

    with httpx.Client(timeout=60.0 if wait else DEFAULT_TIMEOUT) as client:
        resp = client.get(
            url,
            headers={"X-Api-Key": api_key.strip()},
            params=params,
        )
        try:
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 403:
                raise ValueError(
                    f"Mailisk API returned 403 Forbidden. {GET_INBOX_403_SUGGESTION}"
                ) from e
            raise
        return resp.json()
