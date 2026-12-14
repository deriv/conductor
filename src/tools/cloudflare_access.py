"""Domain-scoped Cloudflare Access service-token credentials.

Maps request hostnames to CF Access service tokens so that every protected
domain gets its own ``CF-Access-Client-Id`` / ``CF-Access-Client-Secret``
header pair instead of one global pair being sent to every URL.

The single configuration source is the ``CF_ACCESS_DOMAIN_MAP`` env var: a
JSON object whose keys are hostnames and whose values are either inline
credentials::

    {"test-home-agent.your-app.com": {"client_id": "...", "client_secret": "..."}}

or pointers to dedicated env vars holding the pair (useful when secrets are
injected individually, e.g. from a k8s Secret)::

    {
        "test-home-agent.your-app.com": {
            "client_id_env": "MY_CF_ID",
            "client_secret_env": "MY_CF_SECRET",
        }
    }

Treat the whole map as a secret when it carries inline credentials — its
``CF_ACCESS_`` prefix keeps it covered by the name-based subprocess secret
guards in ``src.tools.command_line_allowed_paths``.

Host matching is case-insensitive. An exact hostname match wins; otherwise
the longest registered parent domain matches (``app.your-app.com`` in the map
also covers ``www.app.your-app.com``), so one entry can cover a whole subdomain
tree.
"""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlparse

from src.logging import get_logger

logger = get_logger(__name__)

CLIENT_ID_HEADER = "CF-Access-Client-Id"
CLIENT_SECRET_HEADER = "CF-Access-Client-Secret"  # nosec B105 — header name, not a credential

DOMAIN_MAP_ENV = "CF_ACCESS_DOMAIN_MAP"


def _registry() -> dict[str, Any]:
    """Parse the CF_ACCESS_DOMAIN_MAP JSON env var into a hostname registry."""
    raw = (os.getenv(DOMAIN_MAP_ENV) or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning(
            "cloudflare_access: %s is not valid JSON — ignoring", DOMAIN_MAP_ENV
        )
        return {}
    if not isinstance(parsed, dict):
        logger.warning("cloudflare_access: %s must be a JSON object", DOMAIN_MAP_ENV)
        return {}
    registry: dict[str, Any] = {}
    for domain, entry in parsed.items():
        if isinstance(domain, str) and domain.strip():
            registry[domain.strip().lower()] = entry
    return registry


def _match_domain(host: str, registry: dict[str, Any]) -> Any | None:
    """Exact match first, then longest registered parent-domain match."""
    host = host.lower()
    if host in registry:
        return registry[host]
    best_domain = ""
    best_entry: Any | None = None
    for domain, entry in registry.items():
        if host.endswith(f".{domain}") and len(domain) > len(best_domain):
            best_domain = domain
            best_entry = entry
    return best_entry


def _credentials_from_entry(host: str, entry: Any) -> tuple[str, str] | None:
    """Resolve a registry entry to a (client_id, client_secret) pair."""
    client_id = client_secret = ""  # nosec B105 — empty placeholder, not a credential
    if isinstance(entry, list | tuple) and len(entry) == 2:
        # (client-id env var, client-secret env var)
        client_id = (os.getenv(str(entry[0])) or "").strip()
        client_secret = (os.getenv(str(entry[1])) or "").strip()
    elif isinstance(entry, dict):
        if "client_id_env" in entry or "client_secret_env" in entry:
            client_id = (os.getenv(str(entry.get("client_id_env") or "")) or "").strip()
            client_secret = (
                os.getenv(str(entry.get("client_secret_env") or "")) or ""
            ).strip()
        else:
            client_id = str(entry.get("client_id") or "").strip()
            client_secret = str(entry.get("client_secret") or "").strip()
    if client_id and client_secret:
        return client_id, client_secret
    if client_id or client_secret:
        logger.warning(
            "cloudflare_access: incomplete service-token pair for '%s' — both "
            "client_id and client_secret are required; no headers will be sent",
            host,
        )
    return None


def cf_access_credentials_for_host(host: str) -> tuple[str, str] | None:
    """Return the (client_id, client_secret) service token for ``host``, if any."""
    host = (host or "").strip().lower()
    if not host:
        return None
    entry = _match_domain(host, _registry())
    if entry is None:
        return None
    return _credentials_from_entry(host, entry)


def cf_access_headers_for_host(host: str) -> dict[str, str]:
    """CF Access service-token headers for ``host``; empty dict when unconfigured."""
    credentials = cf_access_credentials_for_host(host)
    if not credentials:
        return {}
    client_id, client_secret = credentials
    return {
        CLIENT_ID_HEADER: client_id,
        CLIENT_SECRET_HEADER: client_secret,
    }


def cf_access_headers_for_url(url: str) -> dict[str, str]:
    """CF Access service-token headers for the hostname of ``url``.

    Returns an empty dict when the URL has no hostname or the hostname has no
    configured credentials, so callers can safely merge without conditionals.
    """
    url = (url or "").strip()
    if not url:
        return {}
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return {}
    return cf_access_headers_for_host(host)
