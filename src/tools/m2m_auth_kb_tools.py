"""Agent-callable query tools for the M2M auth knowledge base via Supabase.

Provides read-only access to the ``m2m_auth_files`` table which is populated
by the ``sync-m2m-auth`` Edge Function syncing your M2M auth service
repository (``settings.M2M_AUTH_SOURCE_REPO``).

Indexed files
-------------
* ``lambda/singleScopeValidator/index.js`` — scope validator Lambda
* ``lambda/m2mClientList/index.js``         — client list Lambda
* ``script/{scope-validator,claims,owners,builder,environment}.js`` — core scripts
* ``script/README.md``                      — script documentation
* ``template/**/*.yml``                     — CloudFormation templates
* ``doc/{architecture,deployment,go}/**``   — markdown + Go integration docs
* ``README.md``                             — repository overview

Table schema (``supabase/migrations/20260527120000_m2m_auth_sync.sql``)
-----------------------------------------------------------------------
* ``source_repo``  — ``settings.M2M_AUTH_SOURCE_REPO``
* ``file_name``    — relative path, e.g. ``"lambda/singleScopeValidator/index.js"``
* ``raw_content``  — verbatim file source
* ``source_branch``, ``source_sha`` — provenance metadata
* ``search_vector`` — auto-generated tsvector over repo + path + content

Supabase connection
-------------------
Uses the project-wide ``CORE_AUTOMATION_SUPABASE_URL`` / ``CORE_AUTOMATION_SUPABASE_API_KEY`` settings.
"""

from __future__ import annotations

import json
import random
import time
from typing import Any

from postgrest.exceptions import APIError as PostgRESTAPIError

from src.config.settings import settings
from src.logging import get_logger
from supabase import Client, create_client

logger = get_logger(__name__)

_client: Client | None = None


def _source_repo() -> str:
    """Return the ``source_repo`` written by sync-m2m-auth (configurable)."""
    return settings.M2M_AUTH_SOURCE_REPO


def _get_client() -> Client:
    """Return (and lazily create) the shared Supabase client."""
    global _client  # noqa: PLW0603
    if _client is None:
        url = settings.CORE_AUTOMATION_SUPABASE_URL
        key = settings.CORE_AUTOMATION_SUPABASE_API_KEY
        if not url:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_URL must be set for the M2M auth KB tools."
            )
        if not key:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY must be set for the M2M auth KB tools."
            )
        _client = create_client(url, key)
    return _client


def _with_retry(call: Any, context: str = "") -> Any:
    """Retry ``call`` with exponential back-off on transient Supabase errors."""
    max_retries = settings.SUPABASE_MAX_RETRIES
    backoff_base = settings.SUPABASE_BACKOFF_BASE
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return call()
        except PostgRESTAPIError as exc:
            if exc.code and str(exc.code).startswith("4"):
                raise  # 4xx are caller errors — do not retry
            last_error = exc
        except OSError as exc:
            last_error = exc
        if attempt < max_retries:
            jitter = random.uniform(0, backoff_base)  # nosec B311
            time.sleep(backoff_base * (2**attempt) + jitter)
    raise RuntimeError(
        f"Supabase call failed after {max_retries + 1} attempts [{context}]: {last_error}"
    ) from last_error


def _table() -> str:
    """Return the configured M2M auth KB table name."""
    return settings.M2M_AUTH_KB_SUPABASE_TABLE


# ---------------------------------------------------------------------------
# Agent-callable tools
# ---------------------------------------------------------------------------


def m2m_auth_search(
    query: str,
    limit: int = 10,
) -> str:
    """Search the M2M auth knowledge base using full-text search.

    Calls the ``search_m2m_auth_files`` Postgres RPC, which performs a
    tsvector full-text search over file paths and source content from the
    configured M2M auth repository.

    Useful for finding:
      - Scope validation logic (e.g. ``"single resource server"``)
      - Error handling patterns (e.g. ``"UnauthorizedClient"``)
      - Client credential handling (e.g. ``"client_credentials"``)
      - CloudFormation resource configs (e.g. ``"AllowedOAuthScopes"``)

    Args:
        query: Free-text search query (e.g. ``"scope validation error"`` or
               ``"singleResourceServer"`` or ``"claims injection"``).
        limit: Maximum number of results (capped at
               ``M2M_AUTH_KB_SEARCH_MAX_LIMIT``).

    Returns:
        JSON string with ``query``, ``count``, ``total_matches``, and
        ``results`` (each with ``file_name`` and ``relevance_score``).

    """
    limit = min(max(1, limit), settings.M2M_AUTH_KB_SEARCH_MAX_LIMIT)

    try:
        client = _get_client()

        def _rpc() -> Any:
            return client.rpc(
                "search_m2m_auth_files",
                {
                    "search_query": query,
                    "result_limit": limit,
                    "result_offset": 0,
                },
            ).execute()

        response = _with_retry(_rpc, "m2m_auth_search")
        rows: list[dict] = list(getattr(response, "data", None) or [])
        total = int(rows[0].get("total_count", 0)) if rows else 0

        results = [
            {
                "file_name": row.get("file_name"),
                "relevance_score": row.get("rank"),
            }
            for row in rows
        ]

        return json.dumps(
            {
                "query": query,
                "source_repo": _source_repo(),
                "count": len(results),
                "total_matches": total,
                "limit": limit,
                "results": results,
                "tip": (
                    "Use m2m_auth_get_file(file_name) to read the full source "
                    "of a specific file."
                ),
            },
            indent=2,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error("m2m_auth_search_failed", error=exc, exc_info=True)
        return json.dumps(
            {"error": str(exc), "query": query, "count": 0, "results": []}
        )


def m2m_auth_list_files() -> str:
    """List all file paths currently indexed in the M2M auth knowledge base.

    Returns all indexed paths from the configured M2M auth repository, e.g.:
      - ``lambda/singleScopeValidator/index.js``
      - ``lambda/m2mClientList/index.js``
      - ``script/*.{js,md}``
      - ``template/**/*.yml``
      - ``doc/{architecture,deployment,go}/**/*.{md,go}``
      - ``README.md``

    Returns:
        JSON string with ``count`` and ``files`` (list of ``file_name`` strings).

    """
    try:
        client = _get_client()
        files: list[str] = []
        offset = 0
        page_size = 1000

        while True:

            def _page(o: int = offset) -> Any:
                return (
                    client.table(_table())
                    .select("file_name")
                    .eq("source_repo", _source_repo())
                    .order("file_name")
                    .range(o, o + page_size - 1)
                    .execute()
                )

            response = _with_retry(_page, "m2m_auth_list_files")
            page: list[dict] = list(getattr(response, "data", None) or [])
            files.extend(row["file_name"] for row in page if row.get("file_name"))
            if len(page) < page_size:
                break
            offset += page_size

        return json.dumps(
            {
                "source_repo": _source_repo(),
                "count": len(files),
                "files": files,
            },
            indent=2,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error("m2m_auth_list_files_failed", error=exc, exc_info=True)
        return json.dumps({"error": str(exc), "count": 0, "files": []})


def m2m_auth_get_file(file_name: str) -> str:
    """Return the full source for a single file from the M2M auth knowledge base.

    The ``file_name`` must exactly match a path returned by ``m2m_auth_list_files``
    or ``m2m_auth_search``.

    Key files to consult during incident investigation:
      - ``lambda/singleScopeValidator/index.js``   scope validator logic
      - ``lambda/m2mClientList/index.js``           client list handler
      - ``script/scope-validator.js``               scope rule evaluation
      - ``script/claims.js``                        claim injection logic
      - ``script/owners.js``                        client ownership mappings
      - ``template/modules/resource-servers.yml``   registered scopes per service
      - ``template/modules/user-pool-clients.yml``  Cognito client configs
      - ``template/modules/monitoring/cloudwatch.yml`` CloudWatch alarms
      - ``doc/architecture/README.md``              system architecture

    Args:
        file_name: Relative path as indexed, e.g.
                   ``"lambda/singleScopeValidator/index.js"`` or
                   ``"template/modules/resource-servers.yml"``.

    Returns:
        JSON string with ``file_name``, ``source_branch``, ``raw_content``,
        or an error dict if the file is not indexed.

    """
    try:
        client = _get_client()

        def _fetch() -> Any:
            return (
                client.table(_table())
                .select("file_name, source_branch, raw_content")
                .eq("source_repo", _source_repo())
                .eq("file_name", file_name)
                .limit(1)
                .execute()
            )

        response = _with_retry(_fetch, "m2m_auth_get_file")
        rows: list[dict] = list(getattr(response, "data", None) or [])

        if rows:
            row = rows[0]
            return json.dumps(
                {
                    "source_repo": _source_repo(),
                    "file_name": row.get("file_name"),
                    "source_branch": row.get("source_branch"),
                    "raw_content": row.get("raw_content", ""),
                },
                indent=2,
            )
        return json.dumps(
            {
                "source_repo": _source_repo(),
                "file_name": file_name,
                "error": "File not found in knowledge base.",
                "hint": (
                    "Use m2m_auth_list_files() or m2m_auth_search() "
                    "to find valid file_name values."
                ),
            },
            indent=2,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error(
            "m2m_auth_get_file_failed",
            file_name=file_name,
            error=exc,
            exc_info=True,
        )
        return json.dumps({"error": str(exc), "file_name": file_name})


def m2m_auth_find_references(
    identifier: str,
    limit: int = 20,
) -> str:
    """Find all files whose source contains the given identifier string.

    Uses a case-insensitive substring match on the stored content (backed by
    a trigram index for performance). Useful for tracing where a scope name,
    client ID, error code, or function name is referenced across the M2M auth
    service source.

    Args:
        identifier: The exact string to search for (e.g. ``"singleResourceServer"``,
                    ``"AllowedOAuthScopes"``, ``"UnauthorizedClient"``,
                    ``"scope_validator"``).
        limit:      Maximum number of matching files to return (capped at
                    ``M2M_AUTH_KB_SEARCH_MAX_LIMIT``).

    Returns:
        JSON string with ``identifier``, ``count``, and ``files`` list
        (each with ``file_name``).

    """
    limit = min(max(1, limit), settings.M2M_AUTH_KB_SEARCH_MAX_LIMIT)

    try:
        client = _get_client()

        def _fetch() -> Any:
            return (
                client.table(_table())
                .select("file_name")
                .eq("source_repo", _source_repo())
                .ilike("raw_content", f"%{identifier}%")
                .order("file_name")
                .limit(limit)
                .execute()
            )

        response = _with_retry(_fetch, "m2m_auth_find_references")
        rows: list[dict] = list(getattr(response, "data", None) or [])
        files = [row["file_name"] for row in rows if row.get("file_name")]
        return json.dumps(
            {
                "identifier": identifier,
                "source_repo": _source_repo(),
                "count": len(files),
                "files": files,
            },
            indent=2,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error(
            "m2m_auth_find_references_failed",
            identifier=identifier,
            error=exc,
            exc_info=True,
        )
        return json.dumps(
            {"error": str(exc), "identifier": identifier, "count": 0, "files": []}
        )


def m2m_auth_stats() -> str:
    """Return summary statistics for the M2M auth knowledge base.

    Shows the total file count and index status so you can verify the index
    is populated before running searches. Call this first when starting an
    investigation.

    Returns:
        JSON string with ``total_files``, ``source_repo``, ``table``,
        and ``status`` (``"ok"`` when files are indexed, ``"empty"`` otherwise).

    """
    try:
        from postgrest.types import CountMethod  # noqa: PLC0415

        client = _get_client()

        total_resp = _with_retry(
            lambda: (
                client.table(_table())
                .select("file_name", count=CountMethod.exact)
                .eq("source_repo", _source_repo())
                .limit(1)
                .execute()
            ),
            "m2m_auth_stats_total",
        )
        total = int(getattr(total_resp, "count", None) or 0)

        return json.dumps(
            {
                "source_repo": _source_repo(),
                "total_files": total,
                "storage_backend": "supabase",
                "table": _table(),
                "status": "ok" if total > 0 else "empty",
            },
            indent=2,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error("m2m_auth_stats_failed", error=exc, exc_info=True)
        return json.dumps({"error": str(exc)})


TOOLS: list[Any] = [
    m2m_auth_search,
    m2m_auth_list_files,
    m2m_auth_get_file,
    m2m_auth_find_references,
    m2m_auth_stats,
]
