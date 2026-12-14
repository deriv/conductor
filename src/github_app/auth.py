"""GitHub App JWT signing and installation-token minting/caching.

One process-wide ``github_app`` instance is the drop-in replacement for the
old ``settings.GH_TOKEN`` at nearly every GitHub-facing call site. Installation
tokens are cached per installation and refreshed shortly before their ~1 hour
expiry so long-running agent jobs never operate on a stale/expired token.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
import jwt

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

_GITHUB_API = "https://api.github.com"
GITHUB_API_VERSION = "2026-03-10"
# GitHub rejects App JWTs with an expiry further than 10 minutes out.
_JWT_EXPIRY_SECONDS = 9 * 60
# Back-date `iat` to tolerate clock drift between this host and GitHub's —
# the platform is never the spec ideal; a clock drifts (ponytail).
_JWT_CLOCK_SKEW_SECONDS = 60
# Installation tokens last ~1 hour; refresh a bit early to avoid a request
# racing against expiry mid-flight.
_TOKEN_REFRESH_BUFFER_SECONDS = 5 * 60


class GitHubAppConfigError(RuntimeError):
    """Raised when the GitHub App is used without required configuration."""


class GitHubAppAuthError(RuntimeError):
    """Raised when GitHub App authentication (JWT/installation token) fails."""


@dataclass
class _CachedToken:
    token: str
    expires_at: float


def _normalize_private_key(raw_key: str) -> str:
    r"""Undo literal ``\\n`` mangling from env vars / K8s secrets.

    Mirrors the normalization ``scripts/ci/prepare_ssh_key.py`` already applies
    to SSH keys for the same reason.
    """
    key = raw_key.strip()
    if "\\n" in key and "\n" not in key:
        key = key.replace("\\n", "\n")
    return key


def _parse_github_timestamp(value: str) -> float:
    return (
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
    )


class GitHubAppAuth:
    """Mints and caches GitHub App installation tokens.

    Thread-safe so it can be called from sync CI scripts, sync `gh`/git tool
    code, and the async webhook receiver alike.
    """

    def __init__(self) -> None:
        self._installation_id_cache: dict[str, int] = {}
        self._token_cache: dict[tuple[int, tuple[str, ...] | None], _CachedToken] = {}
        self._lock = threading.Lock()

    def _require_config(self) -> tuple[str, str]:
        app_id = settings.CONDUCTOR_GITHUB_APP_ID
        private_key = settings.CONDUCTOR_GITHUB_APP_PRIVATE_KEY
        if not app_id or not private_key:
            raise GitHubAppConfigError(
                "CONDUCTOR_GITHUB_APP_ID and CONDUCTOR_GITHUB_APP_PRIVATE_KEY must be set to use "
                "GitHub App authentication. See "
                "docs/core_automation/github-app-setup-guide.md."
            )
        return app_id, _normalize_private_key(private_key)

    def mint_app_jwt(self) -> str:
        """Return a freshly-signed App-level JWT (~9 minute expiry)."""
        app_id, private_key = self._require_config()
        now = int(time.time())
        payload = {
            "iat": now - _JWT_CLOCK_SKEW_SECONDS,
            "exp": now + _JWT_EXPIRY_SECONDS,
            "iss": app_id,
        }
        return jwt.encode(payload, private_key, algorithm="RS256")

    def _app_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.mint_app_jwt()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
        }

    def get_installation_id(self, owner: str) -> int:
        """Resolve and cache the installation id for an org or user account."""
        owner_key = owner.lower()
        with self._lock:
            cached = self._installation_id_cache.get(owner_key)
        if cached is not None:
            return cached

        with httpx.Client(timeout=15) as client:
            response = client.get(
                f"{_GITHUB_API}/orgs/{owner}/installation",
                headers=self._app_headers(),
            )
            if response.status_code == 404:
                # The App may be installed on a personal account (e.g. the
                # fork-target account) rather than an organization.
                response = client.get(
                    f"{_GITHUB_API}/users/{owner}/installation",
                    headers=self._app_headers(),
                )
            if response.status_code != 200:
                raise GitHubAppAuthError(
                    f"Could not resolve GitHub App installation for '{owner}': "
                    f"HTTP {response.status_code} — {response.text[:300]}"
                )
            installation_id = int(response.json()["id"])

        with self._lock:
            self._installation_id_cache[owner_key] = installation_id
        logger.info(
            "github_app_installation_resolved",
            owner=owner,
            installation_id=installation_id,
        )
        return installation_id

    def _invalidate_installation(self, owner: str) -> None:
        with self._lock:
            self._installation_id_cache.pop(owner.lower(), None)

    def get_installation_token(
        self, installation_id: int, repositories: list[str] | None = None
    ) -> str:
        """Mint (or reuse a cached, not-nearly-expired) installation token."""
        cache_key = (
            installation_id,
            tuple(sorted(repositories)) if repositories else None,
        )
        now = time.time()
        with self._lock:
            cached = self._token_cache.get(cache_key)
        if (
            cached is not None
            and cached.expires_at - _TOKEN_REFRESH_BUFFER_SECONDS > now
        ):
            return cached.token

        body: dict = {"repositories": repositories} if repositories else {}
        with httpx.Client(timeout=15) as client:
            response = client.post(
                f"{_GITHUB_API}/app/installations/{installation_id}/access_tokens",
                headers=self._app_headers(),
                json=body or None,
            )
            if response.status_code != 201:
                # A 404 here means the installation was removed/suspended —
                # bubble up so get_token_for_repo can re-resolve once.
                raise GitHubAppAuthError(
                    f"Could not mint installation token for installation "
                    f"{installation_id}: HTTP {response.status_code} — "
                    f"{response.text[:300]}"
                )
            data = response.json()
            token = data["token"]
            expires_at = _parse_github_timestamp(data["expires_at"])

        with self._lock:
            self._token_cache[cache_key] = _CachedToken(
                token=token, expires_at=expires_at
            )
        return token

    def get_token_for_repo(self, repo: str) -> str:
        """Return a valid installation token scoped to ``owner/name``.

        Drop-in replacement for the old static ``settings.GH_TOKEN`` at almost
        every GitHub-facing call site in this codebase.
        """
        owner = repo.split("/", 1)[0]
        installation_id = self.get_installation_id(owner)
        try:
            return self.get_installation_token(installation_id)
        except GitHubAppAuthError:
            logger.warning(
                "github_app_token_mint_failed_retrying_after_reresolve", owner=owner
            )
            self._invalidate_installation(owner)
            installation_id = self.get_installation_id(owner)
            return self.get_installation_token(installation_id)

    async def get_token_for_repo_async(self, repo: str) -> str:
        """Async wrapper for use from the FastAPI webhook receiver."""
        return await asyncio.to_thread(self.get_token_for_repo, repo)

    async def get_installation_token_by_id_async(
        self, installation_id: int, repositories: list[str] | None = None
    ) -> str:
        """Async wrapper used when a webhook payload already gives us the
        installation id directly (avoids an extra org-lookup round trip).
        """
        return await asyncio.to_thread(
            self.get_installation_token, installation_id, repositories
        )


github_app = GitHubAppAuth()
