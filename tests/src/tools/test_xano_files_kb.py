"""Tests for src.tools.xano_files_kb."""

from __future__ import annotations

import inspect
import json
from unittest.mock import MagicMock, patch

import pytest

from src.config.settings import settings
from src.tools.xano_files_kb import (
    XANO_SOURCE_REPOS,
    bind_xano_kb_tools,
    resolve_source_repo,
    xano_kb_find_callers,
    xano_kb_search,
)

_REPO_A = "your-org/your-xano-repo-a"
_REPO_B = "your-org/your-xano-repo-b"


@pytest.fixture(autouse=True)
def _unified_xano_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "XANO_SUPABASE_TABLE", "xano_files")
    monkeypatch.setattr(
        settings,
        "XANO_SERVICE_REPOS",
        {"service-a": _REPO_A, "service-b": _REPO_B, "broken": "not-a-repo"},
    )
    monkeypatch.setattr(settings, "XANO_SEARCH_MAX_LIMIT", 20)


def test_default_allowlist_uses_neutral_example() -> None:
    # Import-time snapshot of the shipped default; operators configure
    # XANO_SERVICE_REPOS (alias -> owner/repo JSON object).
    assert isinstance(XANO_SOURCE_REPOS, dict)
    for alias, repo in XANO_SOURCE_REPOS.items():
        assert "/" in repo, f"alias {alias!r} maps to non-repo value {repo!r}"
    assert type(settings).model_fields["XANO_SERVICE_REPOS"].default == {
        "example-service": "your-org/your-xano-repo"
    }


def test_resolve_source_repo_accepts_alias_and_full_path() -> None:
    assert resolve_source_repo("service-a") == _REPO_A
    assert resolve_source_repo(_REPO_B) == _REPO_B


def test_resolve_source_repo_ignores_invalid_allowlist_entries() -> None:
    with pytest.raises(ValueError, match="Unknown Xano source_repo"):
        resolve_source_repo("broken")


def test_resolve_source_repo_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="Unknown Xano source_repo"):
        resolve_source_repo("evil/repo")
    with pytest.raises(ValueError, match="required"):
        resolve_source_repo("  ")


def test_xano_kb_search_rejects_unknown_repo_without_rpc() -> None:
    mock_client = MagicMock()
    with patch("src.tools.xano_files_kb.get_supabase_client", return_value=mock_client):
        payload = json.loads(xano_kb_search("partner", source_repo="not-a-repo"))
    assert "error" in payload
    mock_client.rpc.assert_not_called()


def test_xano_kb_search_passes_filter_repo_from_alias() -> None:
    mock_client = MagicMock()
    mock_client.rpc.return_value.execute.return_value = MagicMock(
        data=[{"file_name": "api/a.xs", "rank": 0.9, "total_count": 1}]
    )
    with patch("src.tools.xano_files_kb.get_supabase_client", return_value=mock_client):
        payload = json.loads(xano_kb_search("example query", source_repo="service-a"))

    assert payload["count"] == 1
    assert payload["source_repo"] == _REPO_A
    mock_client.rpc.assert_called_once_with(
        "search_xano_files",
        {
            "search_query": "example query",
            "filter_repo": _REPO_A,
            "result_limit": 10,
            "result_offset": 0,
        },
    )


def test_bind_bakes_repo_and_prefix_without_source_repo_arg() -> None:
    tools = bind_xano_kb_tools("service-a", prefix="service_a_kb", max_limit=20)
    assert [t.__name__ for t in tools] == [
        "service_a_kb_search",
        "service_a_kb_list_files",
        "service_a_kb_get_file",
        "service_a_kb_find_callers",
        "service_a_kb_stats",
    ]
    search, _, _, _, _ = tools
    assert "source_repo" not in inspect.signature(search).parameters

    mock_client = MagicMock()
    mock_client.rpc.return_value.execute.return_value = MagicMock(data=[])
    with patch("src.tools.xano_files_kb.get_supabase_client", return_value=mock_client):
        search("example query")
    mock_client.rpc.assert_called_once_with(
        "search_xano_files",
        {
            "search_query": "example query",
            "filter_repo": _REPO_A,
            "result_limit": 10,
            "result_offset": 0,
        },
    )


def test_bind_prefix_has_no_kb_infix() -> None:
    tools = bind_xano_kb_tools("service-b", prefix="service_b", max_limit=20)
    assert tools[0].__name__ == "service_b_search"
    assert tools[1].__name__ == "service_b_list_files"


def _ilike_mock(data: list[dict] | None = None) -> MagicMock:
    mock_client = MagicMock()
    mock_client.table.return_value.select.return_value.eq.return_value.ilike.return_value.order.return_value.limit.return_value.execute.return_value = MagicMock(
        data=data or []
    )
    return mock_client


def test_find_callers_escapes_percent_in_identifier() -> None:
    mock_client = _ilike_mock()
    with patch("src.tools.xano_files_kb.get_supabase_client", return_value=mock_client):
        payload = json.loads(xano_kb_find_callers("%foo", source_repo="service-a"))

    assert payload["identifier"] == "%foo"
    assert "error" not in payload
    mock_client.table.return_value.select.return_value.eq.return_value.ilike.assert_called_once_with(
        "raw_content", r"%\%foo%"
    )


def test_find_callers_escapes_underscore_in_identifier() -> None:
    mock_client = _ilike_mock()
    with patch("src.tools.xano_files_kb.get_supabase_client", return_value=mock_client):
        payload = json.loads(xano_kb_find_callers("foo_bar", source_repo="service-a"))

    assert payload["identifier"] == "foo_bar"
    assert "error" not in payload
    mock_client.table.return_value.select.return_value.eq.return_value.ilike.assert_called_once_with(
        "raw_content", r"%foo\_bar%"
    )


def test_find_callers_rejects_identifier_shorter_than_three() -> None:
    mock_client = MagicMock()
    with patch("src.tools.xano_files_kb.get_supabase_client", return_value=mock_client):
        payload = json.loads(xano_kb_find_callers("ab", source_repo="service-a"))

    assert payload["error"] == "identifier must be at least 3 characters"
    assert payload["count"] == 0
    mock_client.table.assert_not_called()


def test_search_limit_is_capped_by_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "XANO_SEARCH_MAX_LIMIT", 5)
    mock_client = MagicMock()
    mock_client.rpc.return_value.execute.return_value = MagicMock(data=[])
    with patch("src.tools.xano_files_kb.get_supabase_client", return_value=mock_client):
        payload = json.loads(xano_kb_search("q", source_repo="service-a", limit=50))
    assert payload["limit"] == 5


def test_bind_with_empty_repo_returns_stub_tools() -> None:
    tools = bind_xano_kb_tools("", prefix="example")
    assert [t.__name__ for t in tools][0] == "example_search"
    assert "not configured" in tools[0]("anything")
