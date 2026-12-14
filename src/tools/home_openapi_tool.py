"""Look up API contracts from the synced Supabase catalog.

Rows are populated by the ``sync-core-openapi`` Edge Function (pg_cron every
5 minutes) from ``your-org/your-openapi-specs-repo`` OpenAPI files
(``openapi/openapi.json``, ``openapi/identity_openapi.json``,
``openapi/pii_openapi.json``). ``fetch_home_core_openapi`` never returns the
full documents.
"""

from __future__ import annotations

import json
from typing import Any

from src.config.settings import settings
from src.tools.supabase_kb_client import get_supabase_client, supabase_with_retry

_HTTP_METHODS = frozenset(
    {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
)
_FILTER_MAX_CHARS = 256
_SIMILAR_PATH_LIMIT = 8
_CATALOG_COLUMNS = (
    "source_file,http_method,path,summary,description,operation_id,tags,deprecated"
)
_OPERATION_COLUMNS = "source_file,http_method,path,operation,path_parameters"
_SOURCE_ALIASES = {
    "core": "openapi/openapi.json",
    "identity": "openapi/identity_openapi.json",
    "pii": "openapi/pii_openapi.json",
}


def _operations_table() -> str:
    return settings.CORE_OPENAPI_SUPABASE_TABLE


def _state_table() -> str:
    return settings.CORE_OPENAPI_SYNC_STATE_TABLE


def _normalize_filter(value: str, *, name: str) -> str:
    candidate = value.strip()
    if "\x00" in candidate:
        raise ValueError(f"{name} must not contain a null byte")
    if len(candidate) > _FILTER_MAX_CHARS:
        raise ValueError(
            f"{name} must be at most {_FILTER_MAX_CHARS} characters, "
            f"got {len(candidate)}"
        )
    return candidate


def _resolve_source_file(source: str) -> str | None:
    if not source:
        return None
    alias = _SOURCE_ALIASES.get(source.lower())
    if alias:
        return alias
    return source


def _execute(call: Any, context: str) -> list[dict[str, Any]]:
    response = supabase_with_retry(call, context)
    rows = getattr(response, "data", None) or []
    if not isinstance(rows, list):
        raise ValueError(f"{context} returned a non-list payload")
    return [row for row in rows if isinstance(row, dict)]


def _catalog_row(row: dict[str, Any]) -> dict[str, Any]:
    raw_tags = row.get("tags")
    tags = (
        [tag for tag in raw_tags if isinstance(tag, str)]
        if isinstance(raw_tags, list)
        else []
    )
    method = row.get("http_method")
    path = row.get("path")
    source_file = row.get("source_file")
    return {
        "source_file": source_file if isinstance(source_file, str) else "",
        "method": method if isinstance(method, str) else "",
        "path": path if isinstance(path, str) else "",
        "summary": row.get("summary") if isinstance(row.get("summary"), str) else "",
        "description": (
            row.get("description") if isinstance(row.get("description"), str) else ""
        ),
        "operationId": (
            row.get("operation_id") if isinstance(row.get("operation_id"), str) else ""
        ),
        "tags": tags,
        "deprecated": bool(row.get("deprecated")),
    }


def _sync_state(source_file: str | None = None) -> list[dict[str, Any]]:
    client = get_supabase_client()

    def _call() -> Any:
        query = client.table(_state_table()).select(
            "id,source_url,title,openapi,operation_count,source_sha"
        )
        if source_file:
            query = query.eq("id", source_file)
        return query.execute()

    return _execute(_call, "openapi_sync_state")


def _select_catalog(source_file: str | None = None) -> list[dict[str, Any]]:
    client = get_supabase_client()

    def _call() -> Any:
        query = client.table(_operations_table()).select(_CATALOG_COLUMNS)
        if source_file:
            query = query.eq("source_file", source_file)
        return query.order("path").execute()

    return [_catalog_row(row) for row in _execute(_call, "openapi_catalog")]


def _select_paths(source_file: str | None = None) -> list[str]:
    client = get_supabase_client()

    def _call() -> Any:
        query = client.table(_operations_table()).select("path")
        if source_file:
            query = query.eq("source_file", source_file)
        return query.execute()

    seen: list[str] = []
    for row in _execute(_call, "openapi_paths"):
        path = row.get("path")
        if isinstance(path, str) and path not in seen:
            seen.append(path)
    return seen


def _select_operations(
    path: str, source_file: str | None = None
) -> list[dict[str, Any]]:
    client = get_supabase_client()

    def _call() -> Any:
        query = (
            client.table(_operations_table())
            .select(_OPERATION_COLUMNS)
            .eq("path", path)
        )
        if source_file:
            query = query.eq("source_file", source_file)
        return query.execute()

    return _execute(_call, "openapi_operation")


def _catalog_payload(
    state_rows: list[dict[str, Any]], operations: list[dict[str, Any]]
) -> dict[str, Any]:
    sources = []
    for row in state_rows:
        source_url = row.get("source_url")
        title = row.get("title")
        openapi = row.get("openapi")
        source_id = row.get("id")
        sources.append(
            {
                "source_file": source_id if isinstance(source_id, str) else "",
                "source": source_url if isinstance(source_url, str) else "",
                "title": title if isinstance(title, str) else "",
                "openapi": openapi if isinstance(openapi, str) else "",
            }
        )
    primary = sources[0] if sources else {}
    fallback_source = (
        primary.get("source")
        if isinstance(primary.get("source"), str) and primary.get("source")
        else settings.SPEC_CODER_CORE_OPENAPI_URL
    )
    return {
        "source": fallback_source if len(sources) <= 1 else "multiple",
        "title": primary.get("title", "") if len(sources) <= 1 else "",
        "openapi": primary.get("openapi", "") if len(sources) <= 1 else "",
        "sources": sources,
        "operation_count": len(operations),
        "operations": operations,
        "hint": (
            "Pass path and method to fetch the full operation contract "
            "(request/response schemas). Filter with source=core|identity|pii "
            "when a path exists in more than one spec. Do not invent endpoints "
            "from memory."
        ),
    }


def _similar_paths(needle: str, paths: list[str]) -> list[str]:
    lowered = needle.lower()
    tokens = [part for part in needle.strip("/").lower().split("/") if len(part) >= 3]
    seen: list[str] = []
    for path in paths:
        if path in seen:
            continue
        lowered_path = path.lower()
        if (
            lowered in lowered_path
            or lowered_path in lowered
            or any(token in lowered_path for token in tokens)
        ):
            seen.append(path)
        if len(seen) >= _SIMILAR_PATH_LIMIT:
            break
    return seen


def _resolve_path(path: str, paths: list[str]) -> str | None:
    if path in paths:
        return path
    return next(
        (candidate for candidate in paths if candidate.lower() == path.lower()),
        None,
    )


def _operation_entry(row: dict[str, Any], fallback_path: str) -> dict[str, Any]:
    http_method = row.get("http_method")
    row_path = row.get("path")
    operation = row.get("operation")
    source_file = row.get("source_file")
    entry: dict[str, Any] = {
        "source_file": source_file if isinstance(source_file, str) else "",
        "method": http_method if isinstance(http_method, str) else "",
        "path": row_path if isinstance(row_path, str) else fallback_path,
        "operation": operation if isinstance(operation, dict) else {},
    }
    parameters = row.get("path_parameters")
    if isinstance(parameters, list):
        entry["parameters"] = parameters
    return entry


def _full_operation(path: str, method: str, source_file: str | None) -> dict[str, Any]:
    paths = _select_paths(source_file)
    resolved = _resolve_path(path, paths)
    if resolved is None:
        similar = _similar_paths(path, paths)
        hint = f" Similar paths: {', '.join(similar)}." if similar else ""
        raise ValueError(f"No OpenAPI path {path!r}.{hint}".rstrip())

    rows = _select_operations(resolved, source_file)
    if method:
        matches = [
            row
            for row in rows
            if isinstance(row.get("http_method"), str)
            and row["http_method"].upper() == method.upper()
        ]
        if not matches:
            available = [
                row["http_method"]
                for row in rows
                if isinstance(row.get("http_method"), str)
            ]
            raise ValueError(
                f"No {method.upper()} operation at {resolved!r}. "
                f"Available methods: {', '.join(available) or '(none)'}."
            )
        if len(matches) == 1:
            return _operation_entry(matches[0], resolved)
        return {
            "path": resolved,
            "method": method.upper(),
            "operation_count": len(matches),
            "operations": [_operation_entry(row, resolved) for row in matches],
        }

    operations = [_operation_entry(row, resolved) for row in rows]
    if not operations:
        raise ValueError(f"No HTTP operations at OpenAPI path {resolved!r}.")
    return {
        "path": resolved,
        "operation_count": len(operations),
        "operations": operations,
    }


def fetch_home_core_openapi(
    query: str = "",
    path: str = "",
    method: str = "",
    source: str = "",
) -> str:
    """Look up API contracts from the synced OpenAPI specs.

    The catalog is kept warm in Supabase by ``sync-core-openapi`` from
    ``your-org/your-openapi-specs-repo`` (the synced core, identity, and personal-data specs).
    Do not invent endpoint paths or payload shapes — call this instead.

    Call with no arguments to list every operation. Pass ``query`` to filter
    that catalog. Pass ``path`` (and optionally ``method``) to fetch the full
    operation contract. Pass ``source`` (``core``, ``identity``, ``pii``, or a
    source file path) when a path exists in more than one spec.

    Args:
        query: Optional substring filter for the operation catalog.
        path: OpenAPI path (e.g. ``/accounts/transfer``) for a full contract.
        method: HTTP method (e.g. ``POST``) paired with ``path``.
        source: Optional spec filter (``core``, ``identity``, ``pii``, or file).

    Returns:
        JSON: either an operation catalog or a full operation contract.

    """
    query = _normalize_filter(query, name="query")
    path = _normalize_filter(path, name="path")
    method = _normalize_filter(method, name="method")
    source = _normalize_filter(source, name="source")
    if method and method.lower() not in _HTTP_METHODS:
        raise ValueError(
            f"method must be an HTTP verb ({', '.join(sorted(m.upper() for m in _HTTP_METHODS))})"
        )
    if method and not path:
        raise ValueError("method requires path — pass the OpenAPI path to look up.")
    source_file = _resolve_source_file(source)

    if path:
        return json.dumps(_full_operation(path, method, source_file))

    operations = _select_catalog(source_file)
    if query:
        needle = query.lower()
        operations = [
            row
            for row in operations
            if needle in row["path"].lower()
            or needle in row["summary"].lower()
            or needle in row["description"].lower()
            or needle in row["operationId"].lower()
            or needle in row["source_file"].lower()
            or any(needle in tag.lower() for tag in row["tags"])
        ]
    return json.dumps(_catalog_payload(_sync_state(source_file), operations))
