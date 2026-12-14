"""Tests for value-redacted browser API-discovery helpers."""

from types import SimpleNamespace

import pytest

from src.tools import api_discovery


class _FakeBrowserClient:
    def __init__(self, _base_url: str) -> None:
        self.cleared: tuple[str | None, str | None] | None = None

    def close(self) -> None:
        return None

    def clear_network_requests(
        self, *, target_id: str | None, profile: str | None
    ) -> dict:
        self.cleared = (target_id, profile)
        return {"ok": True}

    def network_requests(self, **_kwargs) -> dict:
        return {
            "requests": [
                {
                    "url": "https://api.example.test/v1/users/42?cursor=secret&limit=10",
                    "method": "POST",
                    "resourceType": "fetch",
                    "headers": {
                        "content-type": "application/json; charset=utf-8",
                        "authorization": "Bearer should-not-leak",
                    },
                    "postData": '{"email":"person@example.test","count":2,"profile":{"name":"Ada"}}',
                    "statusCode": 201,
                    "responseHeaders": {
                        "content-type": "application/json",
                        "set-cookie": "session=should-not-leak",
                    },
                },
                {
                    "url": "https://api.example.test/v1/users/99?cursor=other",
                    "method": "POST",
                    "resourceType": "fetch",
                    "headers": {"content-type": "application/json"},
                    "postData": '{"email":"another@example.test","count":4}',
                    "statusCode": 200,
                    "responseHeaders": {"content-type": "application/json"},
                },
                {
                    "url": "https://example.test/app.js",
                    "method": "GET",
                    "resourceType": "script",
                    "headers": {},
                    "statusCode": 200,
                    "responseHeaders": {},
                },
            ]
        }


def test_get_crawled_api_endpoints_groups_and_redacts(monkeypatch) -> None:
    monkeypatch.setattr(api_discovery, "BrowserClient", _FakeBrowserClient)
    context = SimpleNamespace(invocation_id="550e8400-e29b-41d4-a716-446655440000")

    result = api_discovery.get_crawled_api_endpoints(context)

    assert result["total_observed_requests"] == 3
    assert result["skipped_non_api_requests"] == 1
    endpoint = result["endpoints"]
    assert len(endpoint) == 1
    assert endpoint[0]["endpoint"] == "https://api.example.test/v1/users/:id"
    assert endpoint[0]["query_fields"] == ["cursor", "limit"]
    assert endpoint[0]["observations"] == 2
    assert endpoint[0]["statuses"] == [200, 201]
    assert endpoint[0]["auth_observed"] is True
    assert endpoint[0]["request_body_schemas"][0]["properties"]["email"] == {
        "type": "redacted"
    }
    assert "secret" not in str(result)
    assert "person@example.test" not in str(result)
    assert "should-not-leak" not in str(result)


def test_reset_crawled_api_capture_requires_one_tab(monkeypatch) -> None:
    monkeypatch.setattr(api_discovery, "BrowserClient", _FakeBrowserClient)
    context = SimpleNamespace(invocation_id="invocation")

    with pytest.raises(ValueError, match="target_id is required"):
        api_discovery.reset_crawled_api_capture(context, " ")

    result = api_discovery.reset_crawled_api_capture(context, "tab-1")
    assert result == {"status": "cleared", "target_id": "tab-1"}
