"""Shared read-only query tools for the unified ``xano_files`` catalog.

Every Xano repository indexed by the ``sync-xano-files`` Edge Function (see
its ``XANO_SYNC_SOURCES`` env var) is stored in one table, keyed by
``source_repo``. This module is the only RPC implementation.

* Parameterized ``xano_kb_*`` tools take a required ``source_repo`` (alias or
  allowlisted ``owner/repo`` path). The allowlist comes from the
  ``XANO_SERVICE_REPOS`` setting (JSON object of alias → ``owner/repo``).
  Used by spec_agent / spec_coder / api_agent.
* :func:`bind_xano_kb_tools` returns five callables with a prefix baked in
  (``example_kb_search``, ``xano_search``, …) and no ``source_repo``
  argument, so a domain-bound agent cannot query another repository.

Table schema (``supabase/migrations/20260910030805_unify_xano_files.sql``)
--------------------------------------------------------------------------
* ``source_repo``, ``file_name`` — composite primary key
* ``raw_content`` — verbatim ``.xs`` source
* ``search_vector`` — tsvector over repo + path + content
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from src.config.settings import settings
from src.logging import get_logger
from src.tools.supabase_kb_client import get_supabase_client, supabase_with_retry

logger = get_logger(__name__)


def _configured_source_repos() -> dict[str, str]:
    """Return the alias → ``owner/repo`` allowlist from settings.

    Entries whose value is not an ``owner/repo`` string are ignored.
    """
    configured = getattr(settings, "XANO_SERVICE_REPOS", None) or {}
    repos: dict[str, str] = {}
    for alias, repo in dict(configured).items():
        alias_key = str(alias).strip()
        repo_value = str(repo).strip()
        if alias_key and "/" in repo_value:
            repos[alias_key] = repo_value
    return repos


# Alias → GitHub source_repo, snapshotted from ``settings.XANO_SERVICE_REPOS``
# at import. Full paths in this map are also accepted. ``resolve_source_repo``
# re-reads settings on each call so runtime overrides take effect.
XANO_SOURCE_REPOS: dict[str, str] = _configured_source_repos()

_PAGE_SIZE = 1000


def _table() -> str:
    """Return the configured Xano KB table name."""
    return settings.XANO_SUPABASE_TABLE


def resolve_source_repo(source_repo: str) -> str:
    """Return an allowlisted ``owner/repo`` from an alias or full path.

    Raises:
        ValueError: If ``source_repo`` is blank or not in the allowlist.

    """
    candidate = source_repo.strip()
    if not candidate:
        raise ValueError("source_repo is required")
    repos = _configured_source_repos()
    if candidate in repos:
        return repos[candidate]
    if candidate in repos.values():
        return candidate
    allowed = ", ".join(sorted(repos)) or "none configured"
    raise ValueError(
        f"Unknown Xano source_repo {source_repo!r}. "
        f"Use an alias ({allowed}) or a full allowlisted owner/repo path "
        "(configure XANO_SERVICE_REPOS)."
    )


def _max_limit_for(override: int | None = None) -> int:
    if override is not None:
        return max(1, override)
    return max(1, int(settings.XANO_SEARCH_MAX_LIMIT))


def _cap_limit(limit: int, max_limit: int) -> int:
    return min(max(1, limit), max_limit)


def _search(
    query: str,
    repo: str,
    include_raw: bool,
    limit: int,
    max_limit: int,
    get_file_tip: str,
    log_name: str,
) -> str:
    limit = _cap_limit(limit, max_limit)
    try:
        client = get_supabase_client()

        def _rpc() -> Any:
            return client.rpc(
                "search_xano_files",
                {
                    "search_query": query,
                    "filter_repo": repo,
                    "result_limit": limit,
                    "result_offset": 0,
                },
            ).execute()

        response = supabase_with_retry(_rpc, log_name)
        rows: list[dict] = list(getattr(response, "data", None) or [])
        total = int(rows[0].get("total_count", 0)) if rows else 0
        results = []
        for row in rows:
            entry: dict = {
                "file_name": row.get("file_name"),
                "relevance_score": row.get("rank"),
            }
            if include_raw:
                entry["raw_content"] = row.get("raw_content", "")
            results.append(entry)
        resp: dict = {
            "query": query,
            "source_repo": repo,
            "count": len(results),
            "total_matches": total,
            "limit": limit,
            "results": results,
        }
        if not include_raw:
            resp["tip"] = get_file_tip
        return json.dumps(resp, indent=2)
    except Exception as exc:  # noqa: BLE001
        logger.error(f"{log_name}_failed", error=exc, exc_info=True)
        return json.dumps(
            {
                "error": str(exc),
                "query": query,
                "source_repo": repo,
                "count": 0,
                "results": [],
            }
        )


def _list_files(repo: str, log_name: str) -> str:
    try:
        client = get_supabase_client()
        files: list[str] = []
        offset = 0
        while True:

            def _page(o: int = offset) -> Any:
                return (
                    client.table(_table())
                    .select("file_name")
                    .eq("source_repo", repo)
                    .order("file_name")
                    .range(o, o + _PAGE_SIZE - 1)
                    .execute()
                )

            response = supabase_with_retry(_page, log_name)
            page: list[dict] = list(getattr(response, "data", None) or [])
            files.extend(row["file_name"] for row in page if row.get("file_name"))
            if len(page) < _PAGE_SIZE:
                break
            offset += _PAGE_SIZE
        return json.dumps(
            {"count": len(files), "source_repo": repo, "files": files}, indent=2
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(f"{log_name}_failed", error=exc, exc_info=True)
        return json.dumps(
            {"error": str(exc), "source_repo": repo, "count": 0, "files": []}
        )


def _get_file(file_name: str, repo: str, log_name: str) -> str:
    try:
        client = get_supabase_client()

        def _fetch() -> Any:
            return (
                client.table(_table())
                .select("file_name, raw_content")
                .eq("source_repo", repo)
                .eq("file_name", file_name)
                .limit(1)
                .execute()
            )

        response = supabase_with_retry(_fetch, log_name)
        rows: list[dict] = list(getattr(response, "data", None) or [])
        if rows:
            row = rows[0]
            return json.dumps(
                {
                    "file_name": row.get("file_name"),
                    "source_repo": repo,
                    "raw_content": row.get("raw_content", ""),
                },
                indent=2,
            )
        return json.dumps(
            {
                "file_name": file_name,
                "source_repo": repo,
                "error": "File not found in knowledge base.",
            },
            indent=2,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(
            f"{log_name}_failed_for", file_name=file_name, error=exc, exc_info=True
        )
        return json.dumps(
            {"error": str(exc), "file_name": file_name, "source_repo": repo}
        )


def _escape_ilike(value: str) -> str:
    r"""Escape ``\\``, ``%``, and ``_`` so ILIKE treats them as literals."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _find_callers(
    identifier: str, repo: str, limit: int, max_limit: int, log_name: str
) -> str:
    if len(identifier) < 3:
        return json.dumps(
            {
                "error": "identifier must be at least 3 characters",
                "identifier": identifier,
                "source_repo": repo,
                "count": 0,
                "files": [],
            },
            indent=2,
        )
    limit = _cap_limit(limit, max_limit)
    pattern = f"%{_escape_ilike(identifier)}%"
    try:
        client = get_supabase_client()

        def _fetch() -> Any:
            return (
                client.table(_table())
                .select("file_name")
                .eq("source_repo", repo)
                .ilike("raw_content", pattern)
                .order("file_name")
                .limit(limit)
                .execute()
            )

        response = supabase_with_retry(_fetch, log_name)
        rows: list[dict] = list(getattr(response, "data", None) or [])
        files = [row["file_name"] for row in rows if row.get("file_name")]
        return json.dumps(
            {
                "identifier": identifier,
                "source_repo": repo,
                "count": len(files),
                "files": files,
            },
            indent=2,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(
            f"{log_name}_failed_for", identifier=identifier, error=exc, exc_info=True
        )
        return json.dumps(
            {
                "error": str(exc),
                "identifier": identifier,
                "source_repo": repo,
                "count": 0,
                "files": [],
            }
        )


def _stats(repo: str, log_name: str) -> str:
    try:
        from postgrest.types import CountMethod  # noqa: PLC0415

        client = get_supabase_client()

        def _count() -> Any:
            return (
                client.table(_table())
                .select("file_name", count=CountMethod.exact)
                .eq("source_repo", repo)
                .limit(1)
                .execute()
            )

        response = supabase_with_retry(_count, log_name)
        total = int(getattr(response, "count", None) or 0)
        return json.dumps(
            {
                "total_files": total,
                "storage_backend": "supabase",
                "table": _table(),
                "source_repo": repo,
                "status": "ok" if total > 0 else "empty",
            },
            indent=2,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(f"{log_name}_failed", error=exc, exc_info=True)
        return json.dumps({"error": str(exc), "source_repo": repo})


# ---------------------------------------------------------------------------
# Parameterized tools (spec_agent / spec_coder)
# ---------------------------------------------------------------------------


def _resolved(source_repo: str) -> str | dict[str, str]:
    """Return the allowlisted repo, or an error dict for the agent."""
    try:
        return resolve_source_repo(source_repo)
    except ValueError as exc:
        return {"error": str(exc)}


def xano_kb_search(
    query: str,
    source_repo: str,
    include_raw: bool = False,
    limit: int = 10,
) -> str:
    """Search one allowlisted Xano ``.xs`` catalog via full-text search.

    ``source_repo`` is required: an alias configured in
    ``XANO_SERVICE_REPOS`` (e.g. ``example-service``) or the full allowlisted
    ``owner/repo`` path.

    Args:
        query: Free-text search (file names and ``.xs`` source).
        source_repo: Required domain alias or allowlisted repo path.
        include_raw: If True, include full ``.xs`` source in each result.
        limit: Maximum results (capped per domain).

    Returns:
        JSON with ``query``, ``source_repo``, ``count``, ``results``.

    """
    repo = _resolved(source_repo)
    if isinstance(repo, dict):
        return json.dumps({**repo, "query": query, "count": 0, "results": []})
    return _search(
        query,
        repo,
        include_raw,
        limit,
        _max_limit_for(),
        get_file_tip=(
            "Use xano_kb_get_file(file_name, source_repo=...) to read the full "
            "source of a specific file."
        ),
        log_name="xano_kb_search",
    )


def xano_kb_list_files(source_repo: str) -> str:
    """List ``.xs`` paths indexed for one allowlisted Xano source_repo."""
    repo = _resolved(source_repo)
    if isinstance(repo, dict):
        return json.dumps({**repo, "count": 0, "files": []})
    return _list_files(repo, "xano_kb_list_files")


def xano_kb_get_file(file_name: str, source_repo: str) -> str:
    """Return the full XanoScript source for one file in ``source_repo``."""
    repo = _resolved(source_repo)
    if isinstance(repo, dict):
        return json.dumps({**repo, "file_name": file_name})
    return _get_file(file_name, repo, "xano_kb_get_file")


def xano_kb_find_callers(
    identifier: str,
    source_repo: str,
    limit: int = 20,
) -> str:
    """Find ``.xs`` files in ``source_repo`` whose source contains ``identifier``."""
    repo = _resolved(source_repo)
    if isinstance(repo, dict):
        return json.dumps({**repo, "identifier": identifier, "count": 0, "files": []})
    return _find_callers(
        identifier, repo, limit, _max_limit_for(), "xano_kb_find_callers"
    )


def xano_kb_stats(source_repo: str) -> str:
    """Return file-count stats for one allowlisted Xano source_repo."""
    repo = _resolved(source_repo)
    if isinstance(repo, dict):
        return json.dumps(repo)
    return _stats(repo, "xano_kb_stats")


PARAMETERIZED_TOOLS: list[Callable[..., str]] = [
    xano_kb_search,
    xano_kb_list_files,
    xano_kb_get_file,
    xano_kb_find_callers,
    xano_kb_stats,
]


def _make_unconfigured_tools(prefix: str) -> list[Callable[..., str]]:
    """Return five stub tools that report the repo is not configured."""
    msg = f"Xano KB not configured. Set the repo URL via the {prefix} source_repo."

    def _stub(*args: object, **kwargs: object) -> str:
        return msg

    names = [
        f"{prefix}_search",
        f"{prefix}_list_files",
        f"{prefix}_get_file",
        f"{prefix}_find_callers",
        f"{prefix}_stats",
    ]
    tools = []
    for name in names:
        t = lambda *a, _n=name, **k: msg  # noqa: E731
        t.__name__ = name
        t.__doc__ = msg
        tools.append(t)
    return tools


def bind_xano_kb_tools(
    source_repo: str,
    prefix: str,
    max_limit: int | None = None,
) -> list[Callable[..., str]]:
    """Return five domain-bound tools with ``{prefix}_search`` etc. names.

    The repo is closed over — callers have no ``source_repo`` argument, so a
    domain-bound agent cannot search another repository.  Pass an empty
    string to get stub tools that report the repo is not yet configured.
    """
    if not source_repo.strip():
        return _make_unconfigured_tools(prefix)
    repo = resolve_source_repo(source_repo)
    cap = _max_limit_for(max_limit)
    get_name = f"{prefix}_get_file"
    search_name = f"{prefix}_search"
    list_name = f"{prefix}_list_files"
    callers_name = f"{prefix}_find_callers"
    stats_name = f"{prefix}_stats"

    def search(query: str, include_raw: bool = False, limit: int = 10) -> str:
        return _search(
            query,
            repo,
            include_raw,
            limit,
            cap,
            get_file_tip=f"Use {get_name}(file_name) to read the full source of a specific file.",
            log_name=search_name,
        )

    def list_files() -> str:
        return _list_files(repo, list_name)

    def get_file(file_name: str) -> str:
        return _get_file(file_name, repo, get_name)

    def find_callers(identifier: str, limit: int = 20) -> str:
        return _find_callers(identifier, repo, limit, cap, callers_name)

    def stats() -> str:
        return _stats(repo, stats_name)

    search.__name__ = search_name
    search.__doc__ = f"Search the {repo} Xano ``.xs`` catalog (full-text)."
    list_files.__name__ = list_name
    list_files.__doc__ = f"List ``.xs`` paths indexed for {repo}."
    get_file.__name__ = get_name
    get_file.__doc__ = f"Return the full XanoScript source of one {repo} file."
    find_callers.__name__ = callers_name
    find_callers.__doc__ = f"Find {repo} ``.xs`` files containing ``identifier``."
    stats.__name__ = stats_name
    stats.__doc__ = f"Return file-count stats for {repo}."
    return [search, list_files, get_file, find_callers, stats]
