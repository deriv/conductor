"""Unit tests for src/utils/github_app_auth.py.

Covers JWT round-trip,
installation-token cache reuse, and refresh-near-expiry — all without any
network calls.
"""

import base64
import json
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from src.utils import github_app_auth as auth


def _b64url_decode(segment: str) -> bytes:
    padding_needed = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding_needed)


def _generate_private_key_pem() -> bytes:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def test_build_app_jwt_round_trips_with_the_matching_public_key() -> None:
    private_pem = _generate_private_key_pem()

    token = auth.build_app_jwt("app-id-123", private_pem)

    header_b64, payload_b64, signature_b64 = token.split(".")
    header = json.loads(_b64url_decode(header_b64))
    payload = json.loads(_b64url_decode(payload_b64))
    signature = _b64url_decode(signature_b64)

    assert header == {"alg": "RS256", "typ": "JWT"}  # nosec
    assert payload["iss"] == "app-id-123"  # nosec
    assert payload["exp"] - payload["iat"] == 600  # nosec — 9 min window + 60s backdate

    private_key = serialization.load_pem_private_key(private_pem, password=None)
    private_key.public_key().verify(
        signature,
        f"{header_b64}.{payload_b64}".encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


def test_is_app_configured_reflects_settings(monkeypatch) -> None:
    monkeypatch.setattr(auth.settings, "CONDUCTOR_GITHUB_APP_ID", None)
    monkeypatch.setattr(auth.settings, "CONDUCTOR_GITHUB_APP_PRIVATE_KEY", None)
    assert auth.is_app_configured() is False  # nosec

    monkeypatch.setattr(auth.settings, "CONDUCTOR_GITHUB_APP_ID", "123")
    monkeypatch.setattr(auth.settings, "CONDUCTOR_GITHUB_APP_PRIVATE_KEY", "fake-pem")
    assert auth.is_app_configured() is True  # nosec


def test_installation_token_reuses_cached_token_within_lifetime(monkeypatch) -> None:
    """Two calls for the same org within the token lifetime mint only once."""
    private_pem = _generate_private_key_pem().decode("utf-8")
    monkeypatch.setattr(auth.settings, "CONDUCTOR_GITHUB_APP_ID", "app-id-123")
    monkeypatch.setattr(auth.settings, "CONDUCTOR_GITHUB_APP_PRIVATE_KEY", private_pem)
    monkeypatch.setattr(
        auth.settings, "GITHUB_APP_INSTALLATIONS", json.dumps({"your-org": 42})
    )
    monkeypatch.setattr(
        auth.settings,
        "GITHUB_API_BASE_URL",
        "https://github.example/api/v3/",
    )
    monkeypatch.setattr(auth.settings, "GITHUB_API_VERSION", "2023-01-01")
    auth._token_cache.clear()

    mint_calls = []
    request_headers = []

    class _FakeResponse:
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._payload

    def _fake_post(url, headers, timeout):  # noqa: ANN001
        mint_calls.append(url)
        request_headers.append(headers)
        expires_at = (
            (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        )
        return _FakeResponse({"token": "ghs_first_token", "expires_at": expires_at})

    monkeypatch.setattr(auth.httpx, "post", _fake_post)
    jwt_calls = {"n": 0}
    original_jwt = auth.build_app_jwt

    def _counting_jwt(app_id: str, private_key_pem: bytes) -> str:
        jwt_calls["n"] += 1
        return original_jwt(app_id, private_key_pem)

    monkeypatch.setattr(auth, "build_app_jwt", _counting_jwt)

    first = auth.installation_token("your-org")
    second = auth.installation_token("your-org")

    assert first == "ghs_first_token"  # nosec
    assert second == "ghs_first_token"  # nosec
    assert len(mint_calls) == 1  # nosec — second call reused the cache
    assert mint_calls == [  # nosec
        "https://github.example/api/v3/app/installations/42/access_tokens"
    ]
    assert request_headers[0]["X-GitHub-Api-Version"] == "2023-01-01"  # nosec
    assert jwt_calls["n"] == 1  # nosec — cache hit must not rebuild the JWT


def test_installation_token_refreshes_when_near_expiry(monkeypatch) -> None:
    """A cached token within the refresh margin triggers a fresh mint."""
    private_pem = _generate_private_key_pem().decode("utf-8")
    monkeypatch.setattr(auth.settings, "CONDUCTOR_GITHUB_APP_ID", "app-id-123")
    monkeypatch.setattr(auth.settings, "CONDUCTOR_GITHUB_APP_PRIVATE_KEY", private_pem)
    monkeypatch.setattr(
        auth.settings, "GITHUB_APP_INSTALLATIONS", json.dumps({"your-org": 42})
    )
    auth._token_cache.clear()
    auth._token_cache[42] = auth._CachedToken(
        token="ghs_stale_token",
        expires_at=datetime.now(UTC) + timedelta(minutes=1),
    )

    class _FakeResponse:
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._payload

    def _fake_post(url, headers, timeout):  # noqa: ANN001
        expires_at = (
            (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        )
        return _FakeResponse({"token": "ghs_fresh_token", "expires_at": expires_at})

    monkeypatch.setattr(auth.httpx, "post", _fake_post)

    refreshed = auth.installation_token("your-org")

    assert refreshed == "ghs_fresh_token"  # nosec


def test_installation_token_raises_when_app_not_configured(monkeypatch) -> None:
    monkeypatch.setattr(auth.settings, "CONDUCTOR_GITHUB_APP_ID", None)
    monkeypatch.setattr(auth.settings, "CONDUCTOR_GITHUB_APP_PRIVATE_KEY", None)

    try:
        auth.installation_token("your-org")
        raise AssertionError("expected GitHubAppAuthError")  # nosec
    except auth.GitHubAppAuthError:
        pass


def test_resolve_token_returns_installation_token_when_configured(
    monkeypatch,
) -> None:
    monkeypatch.setattr(auth, "is_app_configured", lambda: True)
    monkeypatch.setattr(auth, "installation_token", lambda org: f"minted-for-{org}")

    assert auth.resolve_token("your-org") == "minted-for-your-org"  # nosec


def test_resolve_token_returns_none_when_app_not_configured(monkeypatch) -> None:
    monkeypatch.setattr(auth, "is_app_configured", lambda: False)

    assert auth.resolve_token("your-org") is None  # nosec


def test_resolve_token_reraises_when_mint_fails(monkeypatch) -> None:
    def _raise(org):  # noqa: ANN001
        raise auth.GitHubAppAuthError("no installation for org")

    monkeypatch.setattr(auth, "is_app_configured", lambda: True)
    monkeypatch.setattr(auth, "installation_token", _raise)

    try:
        auth.resolve_token("your-org")
        raise AssertionError("expected GitHubAppAuthError")  # nosec
    except auth.GitHubAppAuthError:
        pass


def test_resolve_token_reraises_when_http_mint_fails(monkeypatch) -> None:
    def _raise(org):  # noqa: ANN001
        raise auth.httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(auth, "is_app_configured", lambda: True)
    monkeypatch.setattr(auth, "installation_token", _raise)

    try:
        auth.resolve_token("your-org")
        raise AssertionError("expected ConnectTimeout")  # nosec
    except auth.httpx.ConnectTimeout:
        pass
