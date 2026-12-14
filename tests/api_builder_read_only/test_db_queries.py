"""Tests for API Builder read-only database query tools."""

import json

from api_builder_read_only.tools import db_queries


class FakeStorage:
    """Small storage double for query-tool tests."""

    def search(self, query: str, limit: int = 5, offset: int = 0):
        _ = query, limit, offset
        return [
            {
                "file_name": "workflows/login.json",
                "workflow_name": "Login workflow",
                "workflow_id": "workflow-1",
                "optimized_content": (
                    "--- Node 1: Validate Input ---\nID: node-1\nType: script\n"
                ),
                "rank": 0.42,
            }
        ], 1

    def count_workflows(self) -> int:
        return 1

    def count_search_index_rows(self) -> int:
        return 1

    def list_workflows(self):
        return [
            {
                "file_name": "workflows/login.json",
                "workflow_name": "Login workflow",
                "workflow_id": "workflow-1",
            }
        ]

    def list_optimized_contents(self):
        return [
            "--- Node 1: Validate Input ---\nID: node-1\nType: script\n",
        ]

    def get_workflow(self, file_name: str):
        if file_name != "workflows/login.json":
            return None
        return {
            "file_name": "workflows/login.json",
            "workflow_name": "Login workflow",
            "workflow_id": "workflow-1",
            "optimized_content": (
                "--- Node 1: Validate Input ---\nID: node-1\nType: script\n"
            ),
        }


def test_query_tools_use_storage_backend(monkeypatch) -> None:
    """Public tools should format rows from the configured storage backend."""
    fake_storage = FakeStorage()
    monkeypatch.setattr(db_queries, "get_storage", lambda *args, **kwargs: fake_storage)
    monkeypatch.setattr(db_queries.settings, "BUILDSHIP_DB_BACKEND", "supabase")
    monkeypatch.setattr(db_queries.settings, "BUILDSHIP_SUPPORTED_BRANCHES", "")
    db_queries.set_current_branch("your-service-production")

    search_response = json.loads(
        db_queries.buildship_search_workflows("login", include_content=False)
    )
    assert search_response["branch"] == "your-service-production"  # nosec B101
    assert search_response["total_matches"] == 1  # nosec B101
    assert search_response["results"][0]["node_count"] == 1  # nosec B101

    list_response = json.loads(db_queries.buildship_list_workflows())
    assert list_response["workflows"][0]["workflow_name"] == "Login workflow"  # nosec B101

    workflow_response = json.loads(
        db_queries.buildship_get_workflow("workflows/login.json")
    )
    assert workflow_response["workflow_id"] == "workflow-1"  # nosec B101
    assert workflow_response["nodes_summary"][0]["id"] == "node-1"  # nosec B101

    stats_response = json.loads(db_queries.get_statistics())
    assert stats_response["db_backend"] == "supabase"  # nosec B101
    assert stats_response["total_workflows"] == 1  # nosec B101
