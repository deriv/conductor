"""GitHub App authentication: JWT signing and per-org installation tokens.

Runtime module for conductor-server. All in-scope GitHub access (``gh``/``git``/
REST) mints a short-lived installation token here instead of using a static
classic PAT.

Tokens are cached per installation id and refreshed before GitHub's 1-hour
expiry (see ``_REFRESH_MARGIN``).
"""

from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

_REFRESH_MARGIN = timedelta(minutes=5)


class GitHubAppAuthError(RuntimeError):
    """Raised when the GitHub App is not configured or a mint/lookup fails."""


@dataclass
class _CachedToken:
    token: str
    expires_at: datetime


_token_cache: dict[int, _CachedToken] = {}
_installation_map_cache: dict[str, int] | None = None
_lock = threading.Lock()


def _github_api_base_url() -> str:
    return settings.GITHUB_API_BASE_URL.rstrip("/")


def _normalize_pem(raw: str) -> bytes:
    text = raw.strip()
    if "\\n" in text and "\n" not in text:
        text = text.replace("\\n", "\n")
    return text.encode("utf-8")


def is_app_configured() -> bool:
    """Return True when GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY are both set."""
    return bool(settings.GITHUB_APP_ID and settings.GITHUB_APP_PRIVATE_KEY)


def _require_app_credentials() -> tuple[str, bytes]:
    if not settings.GITHUB_APP_ID or not settings.GITHUB_APP_PRIVATE_KEY:
        raise GitHubAppAuthError(
            "GitHub App is not configured: set GITHUB_APP_ID and "
            "GITHUB_APP_PRIVATE_KEY."
        )
    return settings.GITHUB_APP_ID, _normalize_pem(settings.GITHUB_APP_PRIVATE_KEY)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def build_app_jwt(app_id: str, private_key_pem: bytes) -> str:
    """Sign a GitHub App JWT (RS256), per GitHub's app-authentication docs.

    ``exp`` is capped at 10 minutes by GitHub; 9 minutes leaves margin. ``iat``
    is backdated 60s to tolerate clock drift between this host and GitHub.
    """
    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {"iat": now - 60, "exp": now + 540, "iss": app_id}
    signing_input = ".".join(
        _b64url(json.dumps(part, separators=(",", ":")).encode("utf-8"))
        for part in (header, payload)
    )

    private_key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(private_key, rsa.RSAPrivateKey):
        raise GitHubAppAuthError("GitHub App private key must be an RSA key.")
    signature = private_key.sign(
        signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256()
    )
    return f"{signing_input}.{_b64url(signature)}"


def _jwt_headers(jwt: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": settings.GITHUB_API_VERSION,
    }


def _list_installations(jwt: str) -> list[dict]:
    resp = httpx.get(
        f"{_github_api_base_url()}/app/installations",
        headers=_jwt_headers(jwt),
        params={"per_page": 100},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def _installation_map(jwt: str | None = None) -> dict[str, int]:
    global _installation_map_cache

    override = settings.GITHUB_APP_INSTALLATIONS
    if override:
        try:
            raw = json.loads(override)
        except json.JSONDecodeError as exc:
            raise GitHubAppAuthError(
                f"GITHUB_APP_INSTALLATIONS is not valid JSON: {exc}"
            ) from exc
        return {str(k).lower(): int(v) for k, v in raw.items()}

    if _installation_map_cache is not None:
        return _installation_map_cache

    if not jwt:
        app_id, private_key_pem = _require_app_credentials()
        jwt = build_app_jwt(app_id, private_key_pem)
    mapping = {
        (inst.get("account") or {}).get("login", "").lower(): inst["id"]
        for inst in _list_installations(jwt)
        if (inst.get("account") or {}).get("login")
    }
    _installation_map_cache = mapping
    return mapping


def installation_id_for_org(jwt: str | None, org: str) -> int:
    """Resolve an organization login to its GitHub App installation id."""
    mapping = _installation_map(jwt)
    inst_id = mapping.get(org.lower())
    if inst_id is None:
        installed = sorted(mapping) or ["(none)"]
        raise GitHubAppAuthError(
            f"No GitHub App installation found for org '{org}'. App is "
            f"installed in: {installed}. Override with "
            "GITHUB_APP_INSTALLATIONS='{\"org\": <installation_id>}'."
        )
    return inst_id


def installation_token(org: str) -> str:
    """Mint (or reuse a cached, non-expiring-soon) installation token for *org*.

    Thread-safe: concurrent callers for the same org share the cached token
    instead of each minting a fresh one. JWT signing and HTTP mint run only
    on a cache miss so other orgs are not serialized behind a lock.
    """
    inst_id = installation_id_for_org(None, org)
    now = datetime.now(UTC)
    cached = _token_cache.get(inst_id)
    if cached and cached.expires_at - now > _REFRESH_MARGIN:
        return cached.token

    app_id, private_key_pem = _require_app_credentials()
    jwt = build_app_jwt(app_id, private_key_pem)
    resp = httpx.post(
        f"{_github_api_base_url()}/app/installations/{inst_id}/access_tokens",
        headers=_jwt_headers(jwt),
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    expires_at = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
    token = data["token"]
    with _lock:
        cached = _token_cache.get(inst_id)
        now = datetime.now(UTC)
        if cached and cached.expires_at - now > _REFRESH_MARGIN:
            return cached.token
        _token_cache[inst_id] = _CachedToken(token=token, expires_at=expires_at)
        logger.info("minted_github_app_installation_token", org=org, inst_id=inst_id)
        return token


def resolve_token(org: str) -> str | None:
    """Return a fresh per-org GitHub App installation token, or ``None``.

    Returns ``None`` only when the App isn't configured. Mint failures
    (connect timeout, missing installation, HTTP errors) are logged and
    re-raised so callers do not report "not configured" for a network outage.
    There is no static-PAT fallback — the App is the only supported auth path.
    """
    if not is_app_configured():
        return None
    try:
        return installation_token(org)
    except (GitHubAppAuthError, httpx.HTTPError, ValueError, TypeError, KeyError):
        logger.warning("github_app_token_mint_failed", org=org, exc_info=True)
        raise
