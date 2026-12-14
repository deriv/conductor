"""Tests for the agent-updatable service repo registry tools."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, Mock

import pytest

from spec_agent.tools import service_repo_registry_tools as target_module
from src.tools.authz import AgentAuthorizationError


def _fake_client(execute_return: Mock) -> MagicMock:
    """Build a fluent Supabase client mock: every chained call returns itself."""
    client = MagicMock()
    chain = client.table.return_value
    chain.select.return_value = chain
    chain.ilike.return_value = chain
    chain.order.return_value = chain
    chain.limit.return_value = chain
    chain.upsert.return_value = chain
    chain.execute.return_value = execute_return
    return client


def test_service_repo_registry_lookup_returns_matches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A successful lookup should return the matched rows as JSON."""
    rows = [
        {
            "service_name": "example-service",
            "repository": "your-org/example-service",
            "confidence": "confirmed",
            "notes": None,
            "updated_at": "2026-07-01T00:00:00+00:00",
        }
    ]
    client = _fake_client(Mock(data=rows))
    monkeypatch.setattr(target_module, "get_supabase_client", lambda: client)
    monkeypatch.setattr(
        target_module, "supabase_with_retry", lambda call, context="": call()
    )

    result = json.loads(target_module.service_repo_registry_lookup("order"))

    assert result["query"] == "order"
    assert result["count"] == 1
    assert result["matches"] == rows
    client.table.return_value.ilike.assert_called_once_with("service_name", "%order%")


def test_service_repo_registry_lookup_empty_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No matches should return an empty list, not an error."""
    client = _fake_client(Mock(data=[]))
    monkeypatch.setattr(target_module, "get_supabase_client", lambda: client)
    monkeypatch.setattr(
        target_module, "supabase_with_retry", lambda call, context="": call()
    )

    result = json.loads(target_module.service_repo_registry_lookup("unknown-service"))

    assert result["count"] == 0
    assert result["matches"] == []
    assert "error" not in result


def test_service_repo_registry_lookup_handles_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Supabase failures should be captured as an error field, not raised."""
    monkeypatch.setattr(
        target_module,
        "get_supabase_client",
        Mock(side_effect=RuntimeError("connection refused")),
    )

    result = json.loads(target_module.service_repo_registry_lookup("order"))

    assert "connection refused" in result["error"]
    assert result["count"] == 0


def test_service_repo_registry_upsert_persists_confirmed_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A confirmed mapping should be upserted and the persisted row returned."""
    persisted_row = {
        "service_name": "orders",
        "repository": "your-org/example-service",
        "confidence": "confirmed",
        "notes": "confirmed via Delivery Flow",
        "updated_by": "U123",
    }
    client = _fake_client(Mock(data=[persisted_row]))
    monkeypatch.setattr(target_module, "get_supabase_client", lambda: client)
    monkeypatch.setattr(
        target_module, "supabase_with_retry", lambda call, context="": call()
    )
    monkeypatch.setattr(target_module, "check_write_access", Mock())

    result = json.loads(
        target_module.service_repo_registry_upsert(
            service_name="Orders",
            repository="your-org/example-service",
            notes="confirmed via Delivery Flow",
            updated_by="U123",
        )
    )

    assert result["status"] == "ok"
    assert result["row"] == persisted_row
    upsert_call = client.table.return_value.upsert
    upsert_call.assert_called_once()
    payload, kwargs = upsert_call.call_args
    assert payload[0]["service_name"] == "orders"  # normalized to lowercase
    assert kwargs["on_conflict"] == "service_name"


def test_service_repo_registry_upsert_rejects_invalid_confidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An invalid confidence value should be rejected before hitting Supabase."""
    monkeypatch.setattr(target_module, "check_write_access", Mock())
    get_client = Mock()
    monkeypatch.setattr(target_module, "get_supabase_client", get_client)

    result = json.loads(
        target_module.service_repo_registry_upsert(
            service_name="order",
            repository="your-org/example-service",
            confidence="maybe",
        )
    )

    assert "error" in result
    get_client.assert_not_called()


def test_service_repo_registry_upsert_denies_without_write_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Callers without write access should be denied before touching Supabase."""
    monkeypatch.setattr(
        target_module,
        "check_write_access",
        Mock(side_effect=AgentAuthorizationError("write access required")),
    )
    get_client = Mock()
    monkeypatch.setattr(target_module, "get_supabase_client", get_client)

    result = json.loads(
        target_module.service_repo_registry_upsert(
            service_name="order", repository="your-org/example-service"
        )
    )

    assert "write access required" in result["error"]
    get_client.assert_not_called()
