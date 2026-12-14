"""Tests for fetch_home_core_openapi (Supabase catalog / contract lookup)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from src.tools import home_openapi_tool as hot

_CORE = "openapi/openapi.json"
_IDENTITY = "openapi/identity_openapi.json"

_CATALOG_ROWS = [
    {
        "source_file": _CORE,
        "http_method": "POST",
        "path": "/accounts/transfer",
        "summary": "Transfer between accounts",
        "description": "Transfer between accounts.",
        "operation_id": "transfer",
        "tags": ["Accounts"],
        "deprecated": False,
    },
    {
        "source_file": _CORE,
        "http_method": "GET",
        "path": "/accounts/activity",
        "summary": "GET - activity list",
        "description": ("This endpoint lists account activity."),
        "operation_id": "",
        "tags": ["Activity"],
        "deprecated": False,
    },
    {
        "source_file": _CORE,
        "http_method": "POST",
        "path": "/login",
        "summary": "Login",
        "description": "App login",
        "operation_id": "",
        "tags": ["Auth"],
        "deprecated": False,
    },
    {
        "source_file": _IDENTITY,
        "http_method": "POST",
        "path": "/login",
        "summary": "Login",
        "description": "Identity login",
        "operation_id": "",
        "tags": ["login"],
        "deprecated": False,
    },
]

_TRANSFER_OPERATION = {
    "summary": "Transfer between accounts",
    "tags": ["Accounts"],
    "requestBody": {
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "properties": {"amount": {"type": "string"}},
                }
            }
        }
    },
    "responses": {"200": {"description": "ok"}},
}

_OPERATION_ROWS = [
    {
        "source_file": _CORE,
        "http_method": "POST",
        "path": "/accounts/transfer",
        "operation": _TRANSFER_OPERATION,
        "path_parameters": [{"name": "Idempotency-Key", "in": "header"}],
    },
    {
        "source_file": _CORE,
        "http_method": "POST",
        "path": "/login",
        "operation": {"summary": "Login", "tags": ["Auth"]},
        "path_parameters": None,
    },
    {
        "source_file": _IDENTITY,
        "http_method": "POST",
        "path": "/login",
        "operation": {"summary": "Login", "tags": ["login"]},
        "path_parameters": None,
    },
]

_STATE_ROWS = [
    {
        "id": _CORE,
        "source_url": (
            "https://raw.githubusercontent.com/your-org/your-openapi-specs-repo/"
            "master/openapi/openapi.json"
        ),
        "title": "Your Org API",
        "openapi": "3.1.0",
        "operation_count": 3,
        "source_sha": "abc123",
    },
    {
        "id": _IDENTITY,
        "source_url": (
            "https://raw.githubusercontent.com/your-org/your-openapi-specs-repo/"
            "master/openapi/identity_openapi.json"
        ),
        "title": "Your Org Identity",
        "openapi": "3.0.1",
        "operation_count": 1,
        "source_sha": "def456",
    },
]


class _Result:
    def __init__(self, data: list[dict[str, Any]]) -> None:
        self.data = data


class _Query:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self._filters: list[tuple[str, str, Any]] = []

    def select(self, _columns: str) -> _Query:
        return self

    def order(self, _column: str) -> _Query:
        return self

    def eq(self, column: str, value: Any) -> _Query:
        self._filters.append(("eq", column, value))
        return self

    def limit(self, _n: int) -> _Query:
        return self

    def execute(self) -> _Result:
        rows = self._rows
        for op, column, value in self._filters:
            if op == "eq":
                rows = [row for row in rows if row.get(column) == value]
        return _Result(rows)


class _FakeClient:
    def __init__(
        self,
        *,
        catalog: list[dict[str, Any]] | None = None,
        operations: list[dict[str, Any]] | None = None,
        state: list[dict[str, Any]] | None = None,
    ) -> None:
        self._tables = {
            "openapi_endpoints": (operations if operations is not None else catalog)
            or [],
            "openapi_sync_state": state if state is not None else _STATE_ROWS,
        }

    def table(self, name: str) -> _Query:
        return _Query(self._tables[name])


@pytest.fixture(autouse=True)
def _no_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hot, "supabase_with_retry", lambda call, context="": call())


@pytest.fixture(autouse=True)
def _table_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        hot.settings, "CORE_OPENAPI_SUPABASE_TABLE", "openapi_endpoints"
    )
    monkeypatch.setattr(
        hot.settings, "CORE_OPENAPI_SYNC_STATE_TABLE", "openapi_sync_state"
    )


def test_fetch_home_core_openapi_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _FakeClient(catalog=_CATALOG_ROWS)
    monkeypatch.setattr(hot, "get_supabase_client", lambda: client)

    body = json.loads(hot.fetch_home_core_openapi())

    assert body["source"] == "multiple"
    assert body["operation_count"] == 4
    assert {row["path"] for row in body["operations"]} == {
        "/accounts/transfer",
        "/accounts/activity",
        "/login",
    }
    tx = next(row for row in body["operations"] if row["path"] == "/accounts/activity")
    assert tx["summary"] == "GET - activity list"
    assert "account activity" in tx["description"]
    assert tx["source_file"] == _CORE
    assert {src["source_file"] for src in body["sources"]} == {_CORE, _IDENTITY}


def test_fetch_home_core_openapi_source_filters_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        hot, "get_supabase_client", lambda: _FakeClient(catalog=_CATALOG_ROWS)
    )

    body = json.loads(hot.fetch_home_core_openapi(source="identity"))

    assert body["title"] == "Your Org Identity"
    assert body["operation_count"] == 1
    assert body["operations"][0]["path"] == "/login"
    assert body["operations"][0]["source_file"] == _IDENTITY
    assert body["source"].endswith("openapi/identity_openapi.json")


def test_fetch_home_core_openapi_query_filters_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        hot, "get_supabase_client", lambda: _FakeClient(catalog=_CATALOG_ROWS)
    )

    body = json.loads(hot.fetch_home_core_openapi(query="transfer"))

    assert body["operation_count"] == 1
    assert body["operations"][0]["path"] == "/accounts/transfer"
    assert body["operations"][0]["method"] == "POST"

    by_description = json.loads(hot.fetch_home_core_openapi(query="account activity"))
    assert by_description["operation_count"] == 1
    assert by_description["operations"][0]["path"] == "/accounts/activity"


def test_fetch_home_core_openapi_path_returns_full_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        hot,
        "get_supabase_client",
        lambda: _FakeClient(catalog=_CATALOG_ROWS, operations=_OPERATION_ROWS),
    )

    body = json.loads(
        hot.fetch_home_core_openapi(path="/accounts/transfer", method="POST")
    )

    assert body["path"] == "/accounts/transfer"
    assert body["method"] == "POST"
    assert body["source_file"] == _CORE
    assert "requestBody" in body["operation"]
    assert (
        body["operation"]["requestBody"]["content"]["application/json"]["schema"][
            "properties"
        ]["amount"]["type"]
        == "string"
    )
    assert body["parameters"][0]["name"] == "Idempotency-Key"


def test_fetch_home_core_openapi_overlapping_login_returns_both(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        hot,
        "get_supabase_client",
        lambda: _FakeClient(catalog=_CATALOG_ROWS, operations=_OPERATION_ROWS),
    )

    body = json.loads(hot.fetch_home_core_openapi(path="/login", method="POST"))

    assert body["operation_count"] == 2
    assert {row["source_file"] for row in body["operations"]} == {_CORE, _IDENTITY}

    identity_only = json.loads(
        hot.fetch_home_core_openapi(path="/login", method="POST", source="identity")
    )
    assert identity_only["source_file"] == _IDENTITY
    assert identity_only["method"] == "POST"


def test_fetch_home_core_openapi_unknown_path_lists_similar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        hot,
        "get_supabase_client",
        lambda: _FakeClient(catalog=_CATALOG_ROWS, operations=_OPERATION_ROWS),
    )

    with pytest.raises(ValueError, match="Similar paths: /accounts/transfer"):
        hot.fetch_home_core_openapi(path="/accounts/xfer")


def test_fetch_home_core_openapi_wrong_method_lists_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        hot,
        "get_supabase_client",
        lambda: _FakeClient(catalog=_CATALOG_ROWS, operations=_OPERATION_ROWS),
    )

    with pytest.raises(ValueError, match="Available methods: POST"):
        hot.fetch_home_core_openapi(path="/accounts/transfer", method="GET")


def test_fetch_home_core_openapi_method_requires_path() -> None:
    with pytest.raises(ValueError, match="method requires path"):
        hot.fetch_home_core_openapi(method="POST")


def test_fetch_home_core_openapi_rejects_null_byte_filter() -> None:
    with pytest.raises(ValueError, match="null byte"):
        hot.fetch_home_core_openapi(query="transfer\x00")


def test_fetch_home_core_openapi_case_insensitive_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        hot,
        "get_supabase_client",
        lambda: _FakeClient(catalog=_CATALOG_ROWS, operations=_OPERATION_ROWS),
    )

    body = json.loads(hot.fetch_home_core_openapi(path="/Accounts/Transfer"))

    assert body["path"] == "/accounts/transfer"
    assert body["operation_count"] == 1
    assert body["operations"][0]["method"] == "POST"
