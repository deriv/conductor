"""Tests for GitHub App JWT signing and installation-token caching."""

from __future__ import annotations

import time
from http import HTTPStatus
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from src.github_app.auth import GitHubAppAuth, GitHubAppConfigError


def _test_private_key_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


@pytest.fixture
def auth(monkeypatch: pytest.MonkeyPatch) -> GitHubAppAuth:
    pem = _test_private_key_pem()
    monkeypatch.setattr(
        "src.github_app.auth.settings.CONDUCTOR_GITHUB_APP_ID", "123456"
    )
    monkeypatch.setattr(
        "src.github_app.auth.settings.CONDUCTOR_GITHUB_APP_PRIVATE_KEY", pem
    )
    return GitHubAppAuth()


def test_mint_app_jwt_requires_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.github_app.auth.settings.CONDUCTOR_GITHUB_APP_ID", None)
    monkeypatch.setattr(
        "src.github_app.auth.settings.CONDUCTOR_GITHUB_APP_PRIVATE_KEY", None
    )
    with pytest.raises(GitHubAppConfigError):
        GitHubAppAuth().mint_app_jwt()


def test_mint_app_jwt_returns_three_part_token(auth: GitHubAppAuth) -> None:
    token = auth.mint_app_jwt()
    assert token.count(".") == 2


def test_installation_token_cache_hit(auth: GitHubAppAuth) -> None:
    installation_id = 42
    expires_at = time.time() + 3600

    org_response = MagicMock()
    org_response.status_code = HTTPStatus.OK
    org_response.json.return_value = {"id": installation_id}

    token_response = MagicMock()
    token_response.status_code = HTTPStatus.CREATED
    token_response.json.return_value = {
        "token": "ghs_cached_token",
        "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires_at)),
    }

    client = MagicMock()
    client.get.return_value = org_response
    client.post.return_value = token_response
    client.__enter__.return_value = client
    client.__exit__.return_value = None

    with patch("src.github_app.auth.httpx.Client", return_value=client):
        first = auth.get_token_for_repo("your-org/conductor")
        second = auth.get_token_for_repo("your-org/conductor")

    assert first == "ghs_cached_token"
    assert second == "ghs_cached_token"
    assert client.post.call_count == 1


def test_installation_token_refreshes_before_expiry(auth: GitHubAppAuth) -> None:
    installation_id = 7
    soon = time.time() + 120  # inside 5-minute refresh buffer

    org_response = MagicMock()
    org_response.status_code = HTTPStatus.OK
    org_response.json.return_value = {"id": installation_id}

    token_response = MagicMock()
    token_response.status_code = HTTPStatus.CREATED
    token_response.json.side_effect = [
        {
            "token": "ghs_old",
            "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(soon)),
        },
        {
            "token": "ghs_fresh",
            "expires_at": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600)
            ),
        },
    ]

    client = MagicMock()
    client.get.return_value = org_response
    client.post.return_value = token_response
    client.__enter__.return_value = client
    client.__exit__.return_value = None

    with patch("src.github_app.auth.httpx.Client", return_value=client):
        first = auth.get_token_for_repo("your-org/conductor")
        second = auth.get_token_for_repo("your-org/conductor")

    assert first == "ghs_old"
    assert second == "ghs_fresh"
    assert client.post.call_count == 2
