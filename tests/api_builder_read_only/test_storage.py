"""Tests for API Builder read-only storage helpers."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from api_builder_read_only.storage import (
    SupabaseBuildShipWorkflowStorage,
    extract_nodes_summary,
)


def test_extract_nodes_summary_matches_optimizer_output() -> None:
    """Node summaries should match the optimized BuildShip text format."""
    content = """--- Node 1: Validate Input ---
ID: node-1
Type: script
What this node does: Validates trigger input

--- Node 2: Return Response ---
ID: node-2
Type: response
"""

    assert extract_nodes_summary(content) == [  # nosec B101
        {"name": "Validate Input", "id": "node-1", "type": "script"},
        {"name": "Return Response", "id": "node-2", "type": "response"},
    ]


def test_supabase_process_file_upserts_buildship_metadata() -> None:
    """Supabase backend should upsert the BuildShip workflow row shape."""
    mock_table = MagicMock()
    mock_table.upsert.return_value.execute.return_value = None
    mock_client = MagicMock()
    mock_client.table.return_value = mock_table

    with patch(
        "api_builder_read_only.storage.create_client",
        return_value=mock_client,
    ):
        storage = SupabaseBuildShipWorkflowStorage(
            branch="your-service-production",
            url="https://example.supabase.co",
            api_key="test-key",
            table="buildship_workflow_files",
        )

    storage.process_file(
        "workflows/login.json",
        {
            "name": "Login workflow",
            "id": "workflow-1",
            "nodes": [
                {
                    "id": "node-1",
                    "name": "Validate Input",
                    "type": "script",
                }
            ],
        },
    )

    mock_client.table.assert_called_with("buildship_workflow_files")
    _, kwargs = mock_table.upsert.call_args
    row = mock_table.upsert.call_args.args[0]
    assert kwargs == {"on_conflict": "branch,file_name"}  # nosec B101
    assert row["branch"] == "your-service-production"  # nosec B101
    assert row["file_name"] == "workflows/login.json"  # nosec B101
    assert row["workflow_name"] == "Login workflow"  # nosec B101
    assert row["workflow_id"] == "workflow-1"  # nosec B101
    assert row["nodes"][0]["name"] == "Validate Input"  # nosec B101


def test_supabase_flush_database_deletes_current_branch() -> None:
    """Supabase flush should delete rows scoped to the configured branch."""
    mock_delete = MagicMock()
    mock_delete.eq.return_value.execute.return_value = SimpleNamespace(error=None)
    mock_table = MagicMock()
    mock_table.delete.return_value = mock_delete
    mock_client = MagicMock()
    mock_client.table.return_value = mock_table

    with patch(
        "api_builder_read_only.storage.create_client",
        return_value=mock_client,
    ):
        storage = SupabaseBuildShipWorkflowStorage(
            branch="your-service-production",
            url="https://example.supabase.co",
            api_key="test-key",
            table="buildship_workflow_files",
        )

    storage.flush_database()

    mock_client.table.assert_called_with("buildship_workflow_files")
    mock_table.delete.assert_called_once_with()
    mock_delete.eq.assert_called_once_with("branch", "your-service-production")
    mock_delete.eq.return_value.execute.assert_called_once_with()


def test_supabase_flush_database_raises_on_delete_error() -> None:
    """Supabase flush should surface delete errors to the caller."""
    mock_delete = MagicMock()
    mock_delete.eq.return_value.execute.return_value = SimpleNamespace(
        error="delete failed"
    )
    mock_table = MagicMock()
    mock_table.delete.return_value = mock_delete
    mock_client = MagicMock()
    mock_client.table.return_value = mock_table

    with patch(
        "api_builder_read_only.storage.create_client",
        return_value=mock_client,
    ):
        storage = SupabaseBuildShipWorkflowStorage(
            branch="your-service-production",
            url="https://example.supabase.co",
            api_key="test-key",
            table="buildship_workflow_files",
        )

    with pytest.raises(RuntimeError, match="flush_database failed: delete failed"):
        storage.flush_database()
