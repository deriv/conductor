"""Tests for approved service API-contract retrieval."""

from unittest.mock import MagicMock

import pytest

from spec_coder_agent.tools import service_api_contract_tool as target


def _confirmed_mapping(service_name: str = "order") -> str:
    return (
        '{"matches": [{"service_name": "'
        + service_name
        + '", "repository": "your-org/service-orders", "confidence": "confirmed"}]}'
    )


def test_fetches_contract_from_exact_confirmed_repository(monkeypatch) -> None:
    monkeypatch.setattr(target, "service_repo_registry_lookup", _confirmed_mapping)
    monkeypatch.setattr(target.github_app_auth, "resolve_token", lambda _owner: "token")
    response = MagicMock(text='{"openapi":"3.1.0"}')
    monkeypatch.setattr(target.httpx, "get", lambda *args, **kwargs: response)

    body = target.fetch_service_api_contract("order", "api/openapi.yaml", "main")

    assert body == '{"openapi":"3.1.0"}'
    response.raise_for_status.assert_called_once()


@pytest.mark.parametrize(
    "contract_path", ["../openapi.yaml", "/openapi.yaml", "docs/readme.md"]
)
def test_rejects_unsafe_or_non_contract_paths(contract_path: str, monkeypatch) -> None:
    monkeypatch.setattr(target, "service_repo_registry_lookup", _confirmed_mapping)

    with pytest.raises(ValueError, match="contract_path"):
        target.fetch_service_api_contract("order", contract_path)


def test_requires_an_exact_confirmed_service_mapping(monkeypatch) -> None:
    monkeypatch.setattr(
        target,
        "service_repo_registry_lookup",
        lambda _name: '{"matches": [{"service_name": "order", "repository": "your-org/service-orders", "confidence": "suggested"}]}',
    )

    with pytest.raises(ValueError, match="exact, confirmed"):
        target.fetch_service_api_contract("order", "openapi.yaml")


def test_requires_github_app_credentials(monkeypatch) -> None:
    monkeypatch.setattr(target, "service_repo_registry_lookup", _confirmed_mapping)
    monkeypatch.setattr(target.github_app_auth, "resolve_token", lambda _owner: None)

    with pytest.raises(ValueError, match="GitHub App credentials"):
        target.fetch_service_api_contract("order", "openapi.yaml")
