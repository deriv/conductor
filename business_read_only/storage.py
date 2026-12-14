"""Storage backends for business-rules read-only data.

The read-only tools operate on a small file-level model: each rule file has a
``file_name`` and an ``optimized_content`` string. Historically that model lived
only in local SQLite + FTS5. This module keeps SQLite support and adds a
Supabase-backed implementation so agents can read from a centrally-built index
without rebuilding local databases on startup.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Protocol, cast

from postgrest.types import CountMethod

from supabase import Client, create_client

from .config.settings import settings
from .data_ingestor import GoRulesIngestor
from .json_optimiser import optimize_gorules_data

logger = logging.getLogger(__name__)

RulesRow = dict[str, Any]
JsonContent = dict[str, Any] | list[Any]


class BusinessRulesStorage(Protocol):
    """Protocol implemented by business-rules storage backends."""

    def search(
        self, query: str, limit: int = 5, offset: int = 0
    ) -> tuple[list[RulesRow], int]:
        """Search optimized file content and return rows plus total match count."""
        raise NotImplementedError

    def count_files(self) -> int:
        """Return the number of indexed files."""
        raise NotImplementedError

    def count_search_index_rows(self) -> int:
        """Return the number of search-index rows, or file rows for non-FTS backends."""
        raise NotImplementedError

    def list_file_names(self) -> list[str]:
        """Return all file names in stable order."""
        raise NotImplementedError

    def list_optimized_contents(self) -> list[str]:
        """Return all optimized content blobs."""
        raise NotImplementedError

    def get_file(self, file_name: str) -> RulesRow | None:
        """Return one file row by name."""
        raise NotImplementedError

    def find_files_by_node(self, node_name: str, limit: int = 50) -> list[RulesRow]:
        """Return file rows whose optimized content contains a node header."""
        raise NotImplementedError

    def flush_database(self) -> None:
        """Remove indexed data for this backend/scope."""
        raise NotImplementedError

    def process_file(self, file_name: str, json_content: JsonContent) -> None:
        """Optimize and store one GoRules JSON file."""
        raise NotImplementedError


class SQLiteBusinessRulesStorage:
    """SQLite + FTS5 storage backend used by existing local deployments."""

    def __init__(self, db_path: str) -> None:
        """Initialize SQLite storage for a local database path."""
        self.db_path = db_path
        self.ingestor = GoRulesIngestor(db_path=db_path)

    def search(
        self, query: str, limit: int = 5, offset: int = 0
    ) -> tuple[list[RulesRow], int]:
        """Search SQLite FTS and normalize sqlite rows to dictionaries."""
        rows, total_count = self.ingestor.search(query, limit=limit, offset=offset)
        return [dict(row) for row in rows], total_count

    def count_files(self) -> int:
        """Return number of rows in SQLite ``files``."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM files")
            return int(cur.fetchone()[0])

    def count_search_index_rows(self) -> int:
        """Return number of rows in SQLite ``files_fts``."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM files_fts")
            return int(cur.fetchone()[0])

    def list_file_names(self) -> list[str]:
        """Return all SQLite file names."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT file_name FROM files ORDER BY file_name")
            return [str(row[0]) for row in cur.fetchall()]

    def list_optimized_contents(self) -> list[str]:
        """Return all SQLite optimized content blobs."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT optimized_content FROM files")
            return [str(row[0]) for row in cur.fetchall()]

    def get_file(self, file_name: str) -> RulesRow | None:
        """Return one SQLite file row."""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute(
                "SELECT file_name, optimized_content FROM files WHERE file_name = ?",
                (file_name,),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def find_files_by_node(self, node_name: str, limit: int = 50) -> list[RulesRow]:
        """Return SQLite files containing a node header."""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()
            cur.execute(
                """
                SELECT file_name, optimized_content
                FROM files
                WHERE optimized_content LIKE ?
                LIMIT ?
                """,
                (f"%=== NODE: {node_name} (%", limit),
            )
            return [dict(row) for row in cur.fetchall()]

    def flush_database(self) -> None:
        """Flush local SQLite data."""
        self.ingestor.flush_database()

    def process_file(self, file_name: str, json_content: JsonContent) -> None:
        """Process a file into local SQLite."""
        if not isinstance(json_content, dict):
            raise TypeError("SQLite GoRulesIngestor expects a dictionary JSON document")
        self.ingestor.process_file(file_name, json_content)


class SupabaseBusinessRulesStorage:
    """Supabase/Postgres storage backend for centrally-indexed rules."""

    def __init__(
        self,
        scope: str,
        url: str | None = None,
        api_key: str | None = None,
        table: str | None = None,
        project_id: str | None = None,
        source_repo: str | None = None,
        source_branch: str | None = None,
        source_sha: str | None = None,
    ) -> None:
        """Initialize a Supabase rules storage client.

        Args:
            scope: Logical dataset scope, e.g. ``gorules``.
            url: Supabase project URL. Defaults to the project-wide CORE_AUTOMATION_SUPABASE_URL.
            api_key: Supabase key. Defaults to the project-wide CORE_AUTOMATION_SUPABASE_API_KEY.
            table: Table name. Defaults to BUSINESS_RULES_SUPABASE_TABLE.
            project_id: Optional GoRules project ID metadata for writes.
            source_repo: Optional source repository metadata for writes.
            source_branch: Optional source branch metadata for writes.
            source_sha: Optional source SHA metadata for writes.

        """
        self.scope = scope
        self.url = url or settings.CORE_AUTOMATION_SUPABASE_URL
        self.api_key = api_key or settings.CORE_AUTOMATION_SUPABASE_API_KEY
        self.table = table or settings.BUSINESS_RULES_SUPABASE_TABLE
        self.project_id = project_id
        self.source_repo = source_repo
        self.source_branch = source_branch
        self.source_sha = source_sha

        if not self.url:
            raise ValueError("CORE_AUTOMATION_SUPABASE_URL must be set")
        if not self.api_key:
            raise ValueError("CORE_AUTOMATION_SUPABASE_API_KEY must be set")

        self.client: Client = create_client(self.url, self.api_key)

    def search(
        self, query: str, limit: int = 5, offset: int = 0
    ) -> tuple[list[RulesRow], int]:
        """Search Supabase via the ``search_business_rule_files`` RPC.

        If the RPC is not installed yet, falls back to a conservative ILIKE
        search so the tools return useful diagnostics while the migration is
        being applied.
        """
        clean_terms = _query_terms(query)
        if not clean_terms:
            return [], 0

        limit = max(1, min(limit, 100))
        offset = max(0, offset)

        try:
            response = self.client.rpc(
                "search_business_rule_files",
                {
                    "search_scope": self.scope,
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
                "Supabase RPC search failed; falling back to ILIKE search: %s", exc
            )
            return self._fallback_search(clean_terms, limit=limit, offset=offset)

    def _fallback_search(
        self, terms: list[str], limit: int, offset: int
    ) -> tuple[list[RulesRow], int]:
        """Fallback search using chained ILIKE filters through PostgREST."""
        query = self.client.table(self.table).select(
            "file_name, optimized_content", count=CountMethod.exact
        )
        query = query.eq("scope", self.scope)
        for term in terms:
            query = query.ilike("optimized_content", f"%{term}%")
        response = query.order("file_name").range(offset, offset + limit - 1).execute()
        rows = [_normalize_supabase_row(row) for row in _response_rows(response.data)]
        return rows, int(response.count or len(rows))

    def count_files(self) -> int:
        """Return number of rows for this Supabase scope."""
        response = (
            self.client.table(self.table)
            .select("file_name", count=CountMethod.exact)
            .eq("scope", self.scope)
            .limit(1)
            .execute()
        )
        return int(response.count or 0)

    def count_search_index_rows(self) -> int:
        """Return row count; Postgres search index rows map one-to-one with files."""
        return self.count_files()

    def list_file_names(self) -> list[str]:
        """Return all Supabase file names for this scope."""
        return [row["file_name"] for row in self._select_all("file_name")]

    def list_optimized_contents(self) -> list[str]:
        """Return all optimized content blobs for this scope."""
        return [
            row.get("optimized_content", "")
            for row in self._select_all("optimized_content")
        ]

    def get_file(self, file_name: str) -> RulesRow | None:
        """Return one Supabase file row."""
        response = (
            self.client.table(self.table)
            .select("file_name, optimized_content")
            .eq("scope", self.scope)
            .eq("file_name", file_name)
            .limit(1)
            .execute()
        )
        rows = _response_rows(response.data)
        return _normalize_supabase_row(rows[0]) if rows else None

    def find_files_by_node(self, node_name: str, limit: int = 50) -> list[RulesRow]:
        """Return Supabase files containing a node header."""
        response = (
            self.client.table(self.table)
            .select("file_name, optimized_content")
            .eq("scope", self.scope)
            .ilike("optimized_content", f"%=== NODE: {node_name} (%")
            .limit(max(1, min(limit, 1000)))
            .execute()
        )
        return [_normalize_supabase_row(row) for row in _response_rows(response.data)]

    def flush_database(self) -> None:
        """Delete all rows for this Supabase scope."""
        self.client.table(self.table).delete().eq("scope", self.scope).execute()

    def process_file(self, file_name: str, json_content: JsonContent) -> None:
        """Optimize and upsert one rules file into Supabase."""
        optimized_content = optimize_gorules_data(json_content)
        row: dict[str, Any] = {
            "scope": self.scope,
            "project_id": self.project_id,
            "source_repo": self.source_repo,
            "source_branch": self.source_branch,
            "source_sha": self.source_sha,
            "file_name": file_name,
            "optimized_content": optimized_content,
            "nodes": _extract_nodes_summary(optimized_content),
        }
        self.client.table(self.table).upsert(
            row, on_conflict="scope,file_name"
        ).execute()

    def _select_all(self, columns: str, page_size: int = 1000) -> list[RulesRow]:
        """Select all rows for a scope using pagination."""
        rows: list[RulesRow] = []
        offset = 0
        while True:
            response = (
                self.client.table(self.table)
                .select(columns)
                .eq("scope", self.scope)
                .order("file_name")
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
    db_backend: str | None = None,
    db_path: str | None = None,
    storage_scope: str | None = None,
) -> BusinessRulesStorage:
    """Build a storage backend from runtime settings."""
    backend = (db_backend or "supabase").lower().strip()
    if backend == "sqlite":
        if not db_path:
            raise ValueError("db_path is required for sqlite business-rules storage")
        return SQLiteBusinessRulesStorage(db_path=db_path)
    if backend == "supabase":
        return SupabaseBusinessRulesStorage(scope=storage_scope or "gorules")
    raise ValueError(f"Unsupported business-rules storage backend: {db_backend}")


def _query_terms(query: str) -> list[str]:
    """Sanitize a user search string into stable search terms."""
    clean_input = re.sub(r"[^a-zA-Z0-9\s]", " ", query)
    return [term for term in clean_input.split() if term]


def _normalize_supabase_row(row: RulesRow) -> RulesRow:
    """Normalize RPC/table rows to the shape expected by tools."""
    normalized = dict(row)
    if "rank" not in normalized:
        normalized["rank"] = None
    return normalized


def _extract_nodes_summary(optimized_content: str) -> list[dict[str, str]]:
    """Extract node summaries for optional Supabase JSONB metadata."""
    nodes_info = []
    node_pattern = r"=== NODE: ([^(]+) \(([^)]+)\) ==="
    for name, node_type in re.findall(node_pattern, optimized_content):
        nodes_info.append({"name": name.strip(), "type": node_type.strip()})
    return nodes_info


def _response_rows(data: Any) -> list[RulesRow]:
    """Cast Supabase response data to list-of-dicts rows."""
    if not isinstance(data, list):
        return []
    return [cast(RulesRow, row) for row in data if isinstance(row, dict)]


def iter_json_like_files(rules_dir: Path) -> Iterable[Path]:
    """Yield files under ``rules_dir`` that contain valid JSON.

    Kept here so ingestion scripts can reuse the same behavior as the local
    listener: GoRules files may not always use a ``.json`` extension.
    """
    for file_path in sorted(rules_dir.rglob("*")):
        if not file_path.is_file():
            continue
        try:
            with open(file_path, encoding="utf-8") as file_obj:
                json.load(file_obj)
            yield file_path
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            continue
