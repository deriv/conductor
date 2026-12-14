"""Storage backends for API Builder read-only workflow data.

The read-only API Builder tools operate on optimized BuildShip workflow rows.
Historically those rows lived only in branch-specific SQLite + FTS5 databases.
This module keeps that local path and adds a Supabase-backed implementation so
the agent can read from a centrally-built workflow index.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Protocol, cast

from postgrest.types import CountMethod

from src.logging import get_logger
from supabase import Client, create_client

from .config.settings import settings
from .data_ingestor import BuildShipIngestor
from .json_optimiser import optimize_buildship_json

logger = get_logger(__name__)

WorkflowRow = dict[str, Any]
JsonContent = dict[str, Any] | list[Any]


class BuildShipWorkflowStorage(Protocol):
    """Protocol implemented by API Builder workflow storage backends."""

    def search(
        self, query: str, limit: int = 5, offset: int = 0
    ) -> tuple[list[WorkflowRow], int]:
        """Search optimized workflow content and return rows plus total count."""
        raise NotImplementedError

    def count_workflows(self) -> int:
        """Return the number of indexed workflows."""
        raise NotImplementedError

    def count_search_index_rows(self) -> int:
        """Return search-index row count, or workflow rows for non-FTS backends."""
        raise NotImplementedError

    def list_workflows(self) -> list[WorkflowRow]:
        """Return workflow metadata rows in stable order."""
        raise NotImplementedError

    def list_optimized_contents(self) -> list[str]:
        """Return all optimized workflow content blobs."""
        raise NotImplementedError

    def get_workflow(self, file_name: str) -> WorkflowRow | None:
        """Return one workflow row by file name."""
        raise NotImplementedError

    def flush_database(self) -> None:
        """Remove indexed data for this backend/branch."""
        raise NotImplementedError

    def process_file(self, file_name: str, json_content: JsonContent) -> None:
        """Optimize and store one BuildShip workflow JSON document."""
        raise NotImplementedError


class SQLiteBuildShipWorkflowStorage:
    """SQLite + FTS5 storage backend used by existing local deployments."""

    def __init__(self, branch: str, db_base_path: str | None = None) -> None:
        """Initialize SQLite storage for a BuildShip branch."""
        self.branch = branch
        self.ingestor = BuildShipIngestor(branch=branch, db_base_path=db_base_path)
        self.db_path = self.ingestor.db_path

    def search(
        self, query: str, limit: int = 5, offset: int = 0
    ) -> tuple[list[WorkflowRow], int]:
        """Search SQLite FTS and normalize sqlite rows to dictionaries."""
        rows, total_count = self.ingestor.search(query, limit=limit, offset=offset)
        return [dict(row) for row in rows], total_count

    def count_workflows(self) -> int:
        """Return number of rows in SQLite ``workflows``."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM workflows")
            return int(cur.fetchone()[0])

    def count_search_index_rows(self) -> int:
        """Return number of rows in SQLite ``workflows_fts``."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM workflows_fts")
            return int(cur.fetchone()[0])

    def list_workflows(self) -> list[WorkflowRow]:
        """Return all SQLite workflow metadata rows."""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute(
                """
                SELECT file_name, workflow_name, workflow_id
                FROM workflows
                ORDER BY workflow_name
                """
            )
            return [dict(row) for row in cur.fetchall()]

    def list_optimized_contents(self) -> list[str]:
        """Return all SQLite optimized workflow content blobs."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT optimized_content FROM workflows")
            return [str(row[0]) for row in cur.fetchall()]

    def get_workflow(self, file_name: str) -> WorkflowRow | None:
        """Return one SQLite workflow row."""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute(
                """
                SELECT file_name, workflow_name, workflow_id, optimized_content
                FROM workflows
                WHERE file_name = ?
                """,
                (file_name,),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def flush_database(self) -> None:
        """Flush local SQLite data."""
        self.ingestor.flush_database()

    def process_file(self, file_name: str, json_content: JsonContent) -> None:
        """Process a workflow into local SQLite."""
        if not isinstance(json_content, dict):
            raise TypeError(
                "SQLite BuildShipIngestor expects a dictionary JSON document"
            )
        self.ingestor.process_file(file_name, json_content)


class SupabaseBuildShipWorkflowStorage:
    """Supabase/Postgres storage backend for centrally-indexed workflows."""

    def __init__(
        self,
        branch: str,
        url: str | None = None,
        api_key: str | None = None,
        table: str | None = None,
        source_repo: str | None = None,
        source_branch: str | None = None,
        source_sha: str | None = None,
    ) -> None:
        """Initialize a Supabase workflow storage client."""
        self.branch = branch
        self.url = url or settings.CORE_AUTOMATION_SUPABASE_URL
        self.api_key = api_key or settings.CORE_AUTOMATION_SUPABASE_API_KEY
        self.table = table or settings.BUILDSHIP_SUPABASE_TABLE
        self.source_repo = source_repo
        self.source_branch = source_branch or branch
        self.source_sha = source_sha

        if not self.url:
            raise ValueError("CORE_AUTOMATION_SUPABASE_URL must be set")
        if not self.api_key:
            raise ValueError("CORE_AUTOMATION_SUPABASE_API_KEY must be set")

        self.client: Client = create_client(self.url, self.api_key)

    def search(
        self, query: str, limit: int = 5, offset: int = 0
    ) -> tuple[list[WorkflowRow], int]:
        """Search Supabase via the ``search_buildship_workflow_files`` RPC."""
        clean_terms = _query_terms(query)
        if not clean_terms:
            return [], 0

        limit = max(1, min(limit, 100))
        offset = max(0, offset)

        try:
            response = self.client.rpc(
                "search_buildship_workflow_files",
                {
                    "search_branch": self.branch,
                    "search_query": query,
                    "result_limit": limit,
                    "result_offset": offset,
                },
            ).execute()
            rows = _response_rows(response.data)
            total_count = int(rows[0].get("total_count", 0)) if rows else 0
            return [_normalize_supabase_row(row) for row in rows], total_count
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Supabase BuildShip RPC search failed; falling back to ILIKE search: %s",
                exc,
            )
            return self._fallback_search(clean_terms, limit=limit, offset=offset)

    def _fallback_search(
        self, terms: list[str], limit: int, offset: int
    ) -> tuple[list[WorkflowRow], int]:
        """Fallback search using ILIKE filters through PostgREST."""
        query = self.client.table(self.table).select(
            "file_name, workflow_name, workflow_id, optimized_content",
            count=CountMethod.exact,
        )
        query = query.eq("branch", self.branch)
        for term in terms:
            query = query.or_(
                f"file_name.ilike.%{term}%,workflow_name.ilike.%{term}%,optimized_content.ilike.%{term}%"
            )
        response = (
            query.order("workflow_name").range(offset, offset + limit - 1).execute()
        )
        rows = [_normalize_supabase_row(row) for row in _response_rows(response.data)]
        return rows, int(response.count or len(rows))

    def count_workflows(self) -> int:
        """Return number of rows for this Supabase branch."""
        response = (
            self.client.table(self.table)
            .select("file_name", count=CountMethod.exact)
            .eq("branch", self.branch)
            .limit(1)
            .execute()
        )
        return int(response.count or 0)

    def count_search_index_rows(self) -> int:
        """Return row count; Postgres search index rows map one-to-one with workflows."""
        return self.count_workflows()

    def list_workflows(self) -> list[WorkflowRow]:
        """Return all Supabase workflow metadata rows for this branch."""
        return self._select_all("file_name, workflow_name, workflow_id")

    def list_optimized_contents(self) -> list[str]:
        """Return all optimized content blobs for this branch."""
        return [
            row.get("optimized_content", "")
            for row in self._select_all("optimized_content")
        ]

    def get_workflow(self, file_name: str) -> WorkflowRow | None:
        """Return one Supabase workflow row."""
        response = (
            self.client.table(self.table)
            .select("file_name, workflow_name, workflow_id, optimized_content")
            .eq("branch", self.branch)
            .eq("file_name", file_name)
            .limit(1)
            .execute()
        )
        rows = _response_rows(response.data)
        return _normalize_supabase_row(rows[0]) if rows else None

    def flush_database(self) -> None:
        """Delete all rows for this Supabase branch."""
        response = (
            self.client.table(self.table).delete().eq("branch", self.branch).execute()
        )
        if error := getattr(response, "error", None):
            raise RuntimeError(f"flush_database failed: {error}")

    def process_file(self, file_name: str, json_content: JsonContent) -> None:
        """Optimize and upsert one workflow file into Supabase."""
        optimized_content = optimize_buildship_json(json_content)
        workflow_name = (
            json_content.get("name", "Unnamed Workflow")
            if isinstance(json_content, dict)
            else "Unnamed Workflow"
        )
        workflow_id = (
            json_content.get("id", "") if isinstance(json_content, dict) else ""
        )
        row: dict[str, Any] = {
            "branch": self.branch,
            "file_name": file_name,
            "workflow_name": workflow_name,
            "workflow_id": workflow_id,
            "source_repo": self.source_repo,
            "source_branch": self.source_branch,
            "source_sha": self.source_sha,
            "optimized_content": optimized_content,
            "nodes": extract_nodes_summary(optimized_content),
        }
        self.client.table(self.table).upsert(
            row, on_conflict="branch,file_name"
        ).execute()

    def _select_all(self, columns: str, page_size: int = 1000) -> list[WorkflowRow]:
        """Select all rows for a branch using pagination."""
        rows: list[WorkflowRow] = []
        offset = 0
        while True:
            response = (
                self.client.table(self.table)
                .select(columns)
                .eq("branch", self.branch)
                .order("workflow_name")
                .range(offset, offset + page_size - 1)
                .execute()
            )
            page = _response_rows(response.data)
            rows.extend(_normalize_supabase_row(row) for row in page)
            if len(page) < page_size:
                break
            offset += page_size
        return rows


def build_storage(
    *,
    branch: str,
    db_backend: str | None = None,
    db_base_path: str | None = None,
) -> BuildShipWorkflowStorage:
    """Build a storage backend from runtime settings."""
    backend = (db_backend or "supabase").lower().strip()
    if backend == "sqlite":
        return SQLiteBuildShipWorkflowStorage(branch=branch, db_base_path=db_base_path)
    if backend == "supabase":
        return SupabaseBuildShipWorkflowStorage(branch=branch)
    raise ValueError(f"Unsupported BuildShip workflow storage backend: {db_backend}")


def extract_nodes_summary(optimized_content: str) -> list[dict[str, str]]:
    """Extract node summaries for API responses and optional JSONB metadata."""
    nodes_info = []
    node_pattern = r"--- Node \d+: ([^-]+) ---\nID: ([^\n]+)\nType: ([^\n]+)"
    for name, node_id, node_type in re.findall(node_pattern, optimized_content):
        nodes_info.append(
            {
                "name": name.strip(),
                "id": node_id.strip(),
                "type": node_type.strip(),
            }
        )

    if nodes_info:
        return nodes_info

    try:
        data = json.loads(optimized_content)
    except json.JSONDecodeError:
        return []

    nodes = data if isinstance(data, list) else data.get("nodes", [])
    if not isinstance(nodes, list):
        return []

    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_name = node.get("name") or node.get("label") or "Unnamed"
        nodes_info.append(
            {
                "name": str(node_name).strip(),
                "id": str(node.get("id", "")).strip(),
                "type": str(node.get("type", "unknown")).strip(),
            }
        )

    return nodes_info


def _query_terms(query: str) -> list[str]:
    """Sanitize a user search string into stable search terms."""
    clean_input = re.sub(r"[^a-zA-Z0-9\s]", " ", query)
    return [term for term in clean_input.split() if term]


def _normalize_supabase_row(row: WorkflowRow) -> WorkflowRow:
    """Normalize RPC/table rows to the shape expected by tools."""
    normalized = dict(row)
    if "rank" not in normalized:
        normalized["rank"] = None
    return normalized


def _response_rows(data: Any) -> list[WorkflowRow]:
    """Cast Supabase response data to list-of-dicts rows."""
    if not isinstance(data, list):
        return []
    return [cast(WorkflowRow, row) for row in data if isinstance(row, dict)]
