r"""Self-contained GitHub App JWT signing + installation-token minting.

The code-executor image ships without ``src/`` (see ``Dockerfile.executor``),
so it cannot import ``src/utils/github_app_auth.py`` and carries its own
minimal copy instead (design decision D2). Keep both in sync when the auth
logic changes.

Configured via env vars (mounted from a k8s Secret, never baked into the
image): ``GITHUB_APP_ID``, ``GITHUB_APP_PRIVATE_KEY`` (PEM, multi-line or
``\\n``-escaped), and optionally ``GITHUB_APP_INSTALLATIONS`` (a JSON
``{"org": installation_id}`` override for the dynamic installation lookup).
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

_GITHUB_API = "https://api.github.com"
_API_VERSION = "2022-11-28"
_REFRESH_MARGIN = timedelta(minutes=5)


class GitHubAppAuthError(RuntimeError):
    """Raised when the App isn't configured or a mint/lookup fails."""


@dataclass
class _CachedToken:
    token: str
    expires_at: datetime


_token_cache: dict[int, _CachedToken] = {}
_installation_map_cache: dict[str, int] | None = None
_lock = threading.Lock()


def _normalize_pem(raw: str) -> bytes:
    text = raw.strip()
    if "\\n" in text and "\n" not in text:
        text = text.replace("\\n", "\n")
    return text.encode("utf-8")


def is_configured() -> bool:
    return bool(
        os.environ.get("GITHUB_APP_ID") and os.environ.get("GITHUB_APP_PRIVATE_KEY")
    )


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _build_jwt() -> str:
    app_id = os.environ["GITHUB_APP_ID"]
    private_key_pem = _normalize_pem(os.environ["GITHUB_APP_PRIVATE_KEY"])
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
        "X-GitHub-Api-Version": _API_VERSION,
    }


def _installation_map(jwt: str | None = None) -> dict[str, int]:
    global _installation_map_cache

    override = os.environ.get("GITHUB_APP_INSTALLATIONS")
    if override:
        raw = json.loads(override)
        return {str(k).lower(): int(v) for k, v in raw.items()}

    if _installation_map_cache is not None:
        return _installation_map_cache

    if not jwt:
        jwt = _build_jwt()
    resp = httpx.get(
        f"{_GITHUB_API}/app/installations",
        headers=_jwt_headers(jwt),
        params={"per_page": 100},
        timeout=30,
    )
    resp.raise_for_status()
    mapping = {
        (inst.get("account") or {}).get("login", "").lower(): inst["id"]
        for inst in resp.json()
        if (inst.get("account") or {}).get("login")
    }
    _installation_map_cache = mapping
    return mapping


def _installation_id_for_org(org: str) -> int:
    mapping = _installation_map()
    inst_id = mapping.get(org.lower())
    if inst_id is None:
        raise GitHubAppAuthError(
            f"No GitHub App installation found for org '{org}'. Installed "
            f"in: {sorted(mapping) or '(none)'}."
        )
    return inst_id


def mint_installation_token(org: str) -> str:
    """Mint (or reuse a cached, non-expiring-soon) installation token for *org*."""
    if not is_configured():
        raise GitHubAppAuthError("GitHub App is not configured on the executor.")

    inst_id = _installation_id_for_org(org)
    now = datetime.now(UTC)
    cached = _token_cache.get(inst_id)
    if cached and cached.expires_at - now > _REFRESH_MARGIN:
        return cached.token

    jwt = _build_jwt()
    resp = httpx.post(
        f"{_GITHUB_API}/app/installations/{inst_id}/access_tokens",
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
        return token
