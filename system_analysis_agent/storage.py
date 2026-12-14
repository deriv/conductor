"""Supabase storage backend for the Incident Knowledge Base.

Provides read-only access to the code knowledge-base table (default
``buildship_core_api_files``, configurable) which is
populated by the ``sync-incident-kb`` Edge Function.
"""

from __future__ import annotations

import re
from typing import Any

from postgrest.types import CountMethod

from src.logging import get_logger
from supabase import Client, create_client

from .config.settings import settings

logger = get_logger(__name__)

KBRow = dict[str, Any]


def _query_terms(query: str) -> list[str]:
    """Return cleaned, non-empty tokens from *query*."""
    return [t for t in re.split(r"\s+", query.strip()) if t]


def _response_rows(data: Any) -> list[dict[str, Any]]:
    if not data:
        return []
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    return []


class SupabaseIncidentKBStorage:
    """Read-only Supabase client for the incident knowledge base.

    One instance is created per ``(domain, branch)`` pair and bound to the
    agent tools at startup.
    """

    def __init__(
        self,
        domain: str,
        branch: str,
        *,
        url: str | None = None,
        api_key: str | None = None,
        table: str | None = None,
    ) -> None:
        self.domain = domain
        self.branch = branch
        self.table = table or settings.CORE_INCIDENT_KB_SUPABASE_TABLE

        # Resolve the Supabase project for the incident KB.
        # Priority: explicit arg → CORE_INCIDENT_KB_SUPABASE_URL → CORE_AUTOMATION_SUPABASE_URL
        _url = (
            url
            or settings.CORE_INCIDENT_KB_SUPABASE_URL
            or settings.CORE_AUTOMATION_SUPABASE_URL
        )

        # Resolve the API key without requiring a separate k8s secret entry.
        # If the resolved URL matches the conversation-history project the
        # CORE_AUTOMATION_SUPABASE_API_KEY is used automatically, so
        # only CORE_INCIDENT_KB_SUPABASE_URL needs to be set in the configmap.
        if api_key:
            _key: str | None = api_key
        elif settings.CORE_INCIDENT_KB_SUPABASE_API_KEY:
            _key = settings.CORE_INCIDENT_KB_SUPABASE_API_KEY
        else:
            _key = settings.CORE_AUTOMATION_SUPABASE_API_KEY

        if not _url:
            raise ValueError("CORE_AUTOMATION_SUPABASE_URL must be configured")
        if not _key:
            raise ValueError("CORE_AUTOMATION_SUPABASE_API_KEY must be configured")

        self.client: Client = create_client(_url, _key)

    # ------------------------------------------------------------------
    # Public query methods
    # ------------------------------------------------------------------

    def search(
        self,
        query: str,
        limit: int = 10,
        offset: int = 0,
    ) -> tuple[list[KBRow], int]:
        """Full-text search via the ``search_buildship_core_api_files`` RPC.

        Falls back to a trigram ILIKE query when the RPC is unavailable.
        """
        if not _query_terms(query):
            return [], 0

        limit = max(1, min(limit, 100))
        offset = max(0, offset)

        try:
            response = self.client.rpc(
                "search_buildship_core_api_files",
                {
                    "search_domain": self.domain,
                    "search_branch": self.branch,
                    "search_query": query,
                    "result_limit": limit,
                    "result_offset": offset,
                },
            ).execute()
            rows = _response_rows(response.data)
            total_count = int(rows[0].get("total_count", 0)) if rows else 0
            return rows, total_count
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "incident_kb_rpc_search_failed_falling_back_to_ilike",
                domain=self.domain,
                branch=self.branch,
                error=str(exc),
            )
            return self._fallback_search(query, limit=limit, offset=offset)

    def _fallback_search(
        self,
        query: str,
        limit: int,
        offset: int,
    ) -> tuple[list[KBRow], int]:
        """ILIKE fallback when the RPC is unavailable."""
        try:
            pattern = f"%{query.strip()}%"
            response = (
                self.client.from_(self.table)
                .select(
                    "file_path, file_name, workflow_name, content",
                    count=CountMethod.exact,
                )
                .eq("domain", self.domain)
                .eq("branch", self.branch)
                .ilike("content", pattern)
                .order("workflow_name", nullsfirst=False)
                .order("file_path")
                .range(offset, offset + limit - 1)
                .execute()
            )
            rows = _response_rows(response.data)
            total_count = response.count or len(rows)
            return rows, total_count
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "incident_kb_fallback_search_failed",
                domain=self.domain,
                branch=self.branch,
                error=str(exc),
            )
            return [], 0

    def list_workflows(self, limit: int = 100) -> list[KBRow]:
        """Return distinct workflow names indexed for this domain + branch."""
        try:
            response = (
                self.client.from_(self.table)
                .select("workflow_name", count=CountMethod.exact)
                .eq("domain", self.domain)
                .eq("branch", self.branch)
                .not_.is_("workflow_name", "null")
                .order("workflow_name")
                .limit(limit)
                .execute()
            )
            rows = _response_rows(response.data)
            seen: set[str] = set()
            unique: list[KBRow] = []
            for row in rows:
                name = row.get("workflow_name")
                if name and name not in seen:
                    seen.add(name)
                    unique.append({"workflow_name": name})
            return unique
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "incident_kb_list_workflows_failed",
                domain=self.domain,
                branch=self.branch,
                error=str(exc),
            )
            return []

    def get_file(self, file_path: str) -> KBRow | None:
        """Return the full content of one indexed file by its path."""
        try:
            response = (
                self.client.from_(self.table)
                .select("file_path, file_name, workflow_name, content, source_sha")
                .eq("domain", self.domain)
                .eq("branch", self.branch)
                .eq("file_path", file_path)
                .limit(1)
                .execute()
            )
            rows = _response_rows(response.data)
            return rows[0] if rows else None
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "incident_kb_get_file_failed",
                domain=self.domain,
                branch=self.branch,
                file_path=file_path,
                error=str(exc),
            )
            return None

    def stats(self) -> dict[str, Any]:
        """Return row counts per branch for this domain."""
        try:
            response = (
                self.client.from_(self.table)
                .select("branch", count=CountMethod.exact)
                .eq("domain", self.domain)
                .eq("branch", self.branch)
                .execute()
            )
            return {
                "domain": self.domain,
                "branch": self.branch,
                "row_count": response.count or 0,
            }
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "incident_kb_stats_failed",
                domain=self.domain,
                branch=self.branch,
                error=str(exc),
            )
            return {
                "domain": self.domain,
                "branch": self.branch,
                "row_count": -1,
            }
