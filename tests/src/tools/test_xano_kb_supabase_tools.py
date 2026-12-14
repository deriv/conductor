"""Tests for src.tools.xano_kb_supabase_tools bound wrappers."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from src.config.settings import settings
from src.tools.xano_kb_supabase_tools import (
    TOOLS,
    xano_get_file,
    xano_list_files,
    xano_search,
)


@pytest.fixture(autouse=True)
def _unified_xano_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "XANO_SUPABASE_TABLE", "xano_files")


def test_tools_export_matches_agent_prompt_surface() -> None:
    """Agent prompt references these five tool names; keep them stable."""
    assert {t.__name__ for t in TOOLS} == {  # nosec
        "xano_search",
        "xano_list_files",
        "xano_get_file",
        "xano_find_callers",
        "xano_stats",
    }


def test_xano_search_uses_supabase_rpc() -> None:
    mock_client = MagicMock()
    mock_client.rpc.return_value.execute.return_value = MagicMock(
        data=[{"file_name": "apis/example.xs", "rank": 0.9, "total_count": 1}]
    )

    with patch(
        "src.tools.xano_files_kb.get_supabase_client",
        return_value=mock_client,
    ):
        payload = json.loads(xano_search("example order"))

    assert payload["count"] == 1  # nosec
    assert payload["results"][0]["file_name"] == "apis/example.xs"  # nosec
    mock_client.rpc.assert_called_once_with(
        "search_xano_files",
        {
            "search_query": "example order",
            "filter_repo": "your-org/your-xano-repo",
            "result_limit": 10,
            "result_offset": 0,
        },
    )


def test_xano_list_files_reads_xano_files_table() -> None:
    mock_client = MagicMock()
    mock_client.table.return_value.select.return_value.eq.return_value.order.return_value.range.return_value.execute.return_value = MagicMock(
        data=[{"file_name": "a.xs"}, {"file_name": "b.xs"}]
    )

    with patch(
        "src.tools.xano_files_kb.get_supabase_client",
        return_value=mock_client,
    ):
        payload = json.loads(xano_list_files())

    assert payload["count"] == 2  # nosec
    mock_client.table.assert_called_with("xano_files")


def test_xano_get_file_returns_error_for_missing_file() -> None:
    mock_client = MagicMock()
    mock_client.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value = MagicMock(
        data=[]
    )

    with patch(
        "src.tools.xano_files_kb.get_supabase_client",
        return_value=mock_client,
    ):
        payload = json.loads(xano_get_file("missing.xs"))

    assert "error" in payload  # nosec
