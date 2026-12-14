"""Domain-scoped Cloudflare Access service-token resolution (CF_ACCESS_DOMAIN_MAP)."""

from __future__ import annotations

import json

import pytest

from src.tools import cloudflare_access as cfa

ORG_HOST = "test-home-agent.your-app.com"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "CF_ACCESS_DOMAIN_MAP",
        "APP_CF_ID",
        "APP_CF_SECRET",
        "ORG_CF_ID",
        "ORG_CF_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)


def _map_with_app_inline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "CF_ACCESS_DOMAIN_MAP",
        json.dumps(
            {ORG_HOST: {"client_id": "your-cf-id", "client_secret": "your-cf-secret"}}
        ),
    )


def test_headers_from_inline_map_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    _map_with_app_inline(monkeypatch)

    assert cfa.cf_access_headers_for_url(f"https://{ORG_HOST}/home") == {  # nosec
        "CF-Access-Client-Id": "your-cf-id",
        "CF-Access-Client-Secret": "your-cf-secret",
    }


def test_headers_from_env_pointer_map_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "CF_ACCESS_DOMAIN_MAP",
        json.dumps(
            {
                ORG_HOST: {
                    "client_id_env": "ORG_CF_ID",
                    "client_secret_env": "ORG_CF_SECRET",
                }
            }
        ),
    )
    monkeypatch.setenv("ORG_CF_ID", "your-cf-id")
    monkeypatch.setenv("ORG_CF_SECRET", "your-cf-secret")

    headers = cfa.cf_access_headers_for_url(f"https://{ORG_HOST}")
    assert headers["CF-Access-Client-Id"] == "your-cf-id"  # nosec
    assert headers["CF-Access-Client-Secret"] == "your-cf-secret"  # nosec


def test_no_map_means_no_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    assert cfa.cf_access_headers_for_url(f"https://{ORG_HOST}") == {}  # nosec


def test_unknown_domain_gets_no_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    _map_with_app_inline(monkeypatch)

    assert cfa.cf_access_headers_for_url("https://preview.example.com") == {}  # nosec


def test_incomplete_pair_sends_no_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "CF_ACCESS_DOMAIN_MAP",
        json.dumps({ORG_HOST: {"client_id": "your-cf-id"}}),
    )
    assert cfa.cf_access_headers_for_url(f"https://{ORG_HOST}") == {}  # nosec

    monkeypatch.setenv(
        "CF_ACCESS_DOMAIN_MAP",
        json.dumps({ORG_HOST: {"client_secret": "your-cf-secret"}}),
    )
    assert cfa.cf_access_headers_for_url(f"https://{ORG_HOST}") == {}  # nosec


def test_subdomain_matches_registered_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "CF_ACCESS_DOMAIN_MAP",
        json.dumps(
            {
                "your-app.com": {
                    "client_id_env": "APP_CF_ID",
                    "client_secret_env": "APP_CF_SECRET",
                }
            }
        ),
    )
    monkeypatch.setenv("APP_CF_ID", "parent-id")
    monkeypatch.setenv("APP_CF_SECRET", "parent-secret")

    headers = cfa.cf_access_headers_for_url("https://anything.your-app.com/x")
    assert headers["CF-Access-Client-Id"] == "parent-id"  # nosec
    assert headers["CF-Access-Client-Secret"] == "parent-secret"  # nosec


def test_exact_match_beats_parent_suffix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "CF_ACCESS_DOMAIN_MAP",
        json.dumps(
            {
                "your-app.com": {
                    "client_id": "parent-id",
                    "client_secret": "parent-secret",
                },
                ORG_HOST: {"client_id": "exact-id", "client_secret": "exact-secret"},
            }
        ),
    )

    headers = cfa.cf_access_headers_for_url(f"https://{ORG_HOST}")
    assert headers["CF-Access-Client-Id"] == "exact-id"  # nosec
    headers = cfa.cf_access_headers_for_url("https://www.your-app.com")
    assert headers["CF-Access-Client-Id"] == "parent-id"  # nosec


def test_domain_map_invalid_json_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CF_ACCESS_DOMAIN_MAP", "{not json")
    assert cfa.cf_access_headers_for_url(f"https://{ORG_HOST}") == {}  # nosec


def test_domain_map_non_object_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CF_ACCESS_DOMAIN_MAP", '["not", "an", "object"]')
    assert cfa.cf_access_headers_for_url(f"https://{ORG_HOST}") == {}  # nosec


def test_host_matching_is_case_insensitive(monkeypatch: pytest.MonkeyPatch) -> None:
    _map_with_app_inline(monkeypatch)

    headers = cfa.cf_access_headers_for_url(f"https://{ORG_HOST.upper()}/x")
    assert headers["CF-Access-Client-Id"] == "your-cf-id"  # nosec


def test_empty_and_invalid_urls_return_no_headers() -> None:
    assert cfa.cf_access_headers_for_url("") == {}  # nosec
    assert cfa.cf_access_headers_for_url("not a url") == {}  # nosec
    assert cfa.cf_access_headers_for_host("") == {}  # nosec
