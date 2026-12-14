"""Database query tools for the read-only business rules agent.

The public tool functions in this module are intentionally stable. Internally
they now route through a storage abstraction that supports the existing local
SQLite database and a Supabase/Postgres backend.
"""

from __future__ import annotations

import contextvars
import csv
import io
import json
import re
import threading
from typing import Any

from src.logging import get_logger

from ..config.settings import settings
from ..data_ingestor import GoRulesIngestor
from ..json_optimiser import clean_stored_optimized_content
from ..storage import BusinessRulesStorage, build_storage

logger = get_logger(__name__)

# Storage cache: shared across the process. Keyed by backend/path/scope.
_storages: dict[tuple[str, str, str], BusinessRulesStorage] = {}
_storages_lock = threading.Lock()

# Per-async-task current database path, replacing the old module global.
# Each request can set its own db path without affecting concurrent requests.
_current_db_path_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_current_db_path_var", default=None
)


def _extract_nodes_summary(optimized_content: str) -> list[dict[str, str]]:
    """Extract summary of nodes from optimized content."""
    nodes_info = []
    node_pattern = r"=== NODE: ([^(]+) \(([^)]+)\) ==="
    matches = re.findall(node_pattern, optimized_content)

    for name, node_type in matches:
        nodes_info.append(
            {
                "name": name.strip(),
                "type": node_type.strip(),
            }
        )

    return nodes_info


def _extract_node_content(optimized_content: str, node_name: str) -> str | None:
    """Extract a specific node's content from optimized content."""
    pattern = rf"(=== NODE: {re.escape(node_name)} \([^)]+\) ===.*?)(?=\n=== NODE: |\Z)"
    match = re.search(pattern, optimized_content, re.DOTALL)

    if match:
        return match.group(1).strip()

    return None


def _parse_decision_table_rules(node_content: str) -> dict[str, Any] | None:
    """Parse decision table CSV rules from node content."""
    inputs_match = re.search(r"Inputs: ([^\n]+)", node_content)
    outputs_match = re.search(r"Outputs: ([^\n]+)", node_content)

    if not inputs_match or not outputs_match:
        return None

    inputs = [i.strip() for i in inputs_match.group(1).split(",")]
    outputs = [o.strip() for o in outputs_match.group(1).split(",")]

    csv_match = re.search(
        r"--- Rules Table \(CSV Representation\) ---\n(.*?)(?=\n=== NODE: |\Z)",
        node_content,
        re.DOTALL,
    )

    if not csv_match:
        return {
            "inputs": inputs,
            "outputs": outputs,
            "rules": [],
            "rule_count": 0,
        }

    csv_content = csv_match.group(1).strip()
    csv_reader = csv.DictReader(
        io.StringIO(csv_content),
        quoting=csv.QUOTE_MINIMAL,
        doublequote=True,
        skipinitialspace=True,
    )
    rules = []

    for row in csv_reader:
        cleaned_row = {}
        for key, value in row.items():
            if value is None:
                cleaned_row[key] = ""
            else:
                cleaned_value = str(value).strip()
                cleaned_value = cleaned_value.replace('"""', '"')
                cleaned_value = cleaned_value.replace('""', '"')

                if (
                    len(cleaned_value) >= 2
                    and cleaned_value[0] == '"'
                    and cleaned_value[-1] == '"'
                ):
                    cleaned_value = cleaned_value[1:-1]

                if cleaned_value.startswith("[") and cleaned_value.endswith("]"):
                    cleaned_value = cleaned_value.replace('\\"', '"')

                cleaned_row[key] = cleaned_value
        rules.append(cleaned_row)

    return {
        "inputs": inputs,
        "outputs": outputs,
        "rules": rules,
        "rule_count": len(rules),
        "headers": list(rules[0].keys()) if rules else [],
    }


_SQLITE_DEFAULT_DB_PATH = "/tmp/go_rules.db"  # nosec


def _effective_db_path(
    db_path: str | None = None,
    db_backend: str | None = None,
) -> str:
    """Return the SQLite DB path for cache keys; empty when using Supabase."""
    if db_path:
        return db_path
    ctx_path = _current_db_path_var.get()
    if ctx_path:
        return ctx_path
    backend = (db_backend or settings.BUSINESS_RULES_DB_BACKEND).lower().strip()
    if backend == "supabase":
        return ""
    return _SQLITE_DEFAULT_DB_PATH


def _storage_key(
    db_backend: str | None, db_path: str | None, storage_scope: str | None
) -> tuple[str, str, str]:
    """Build a stable cache key for a storage instance."""
    backend = (db_backend or settings.BUSINESS_RULES_DB_BACKEND).lower().strip()
    return (
        backend,
        _effective_db_path(db_path, backend),
        storage_scope or settings.GORULES_STORAGE_SCOPE,
    )


def get_storage(
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
) -> BusinessRulesStorage:
    """Get a cached storage backend for the requested database/scope."""
    key = _storage_key(db_backend, db_path, storage_scope)
    with _storages_lock:
        if key not in _storages:
            backend, effective_db_path, effective_scope = key
            logger.info(
                "Creating business rules storage: backend=%s db_path=%s scope=%s",
                backend,
                effective_db_path,
                effective_scope,
            )
            _storages[key] = build_storage(
                db_backend=backend,
                db_path=effective_db_path,
                storage_scope=effective_scope,
            )
        return _storages[key]


def get_ingestor(db_path: str | None = None) -> GoRulesIngestor:
    """Get the legacy SQLite GoRulesIngestor instance.

    This function is kept for compatibility with older imports. New query code
    should use ``get_storage``.
    """
    storage = get_storage(db_path=db_path, db_backend="sqlite")
    ingestor = getattr(storage, "ingestor", None)
    if not isinstance(ingestor, GoRulesIngestor):
        raise TypeError("Configured storage does not expose a SQLite GoRulesIngestor")
    return ingestor


def set_database_path(db_path: str) -> None:
    """Set the current database path for subsequent queries.

    The path is stored in a ContextVar so concurrent requests can use different
    databases without overwriting a process-wide module global.
    """
    _current_db_path_var.set(db_path)
    logger.info("current_database_path_set_to", db_path=db_path)


def clear_ingestors(db_path: str | None = None) -> None:
    """Clear cached storage/ingestor instances."""
    global _storages  # noqa: PLW0603

    with _storages_lock:
        if db_path:
            logger.info("clearing_storage_cache_for_db_path", db_path=db_path)
            _storages = {
                key: value for key, value in _storages.items() if key[1] != db_path
            }
        else:
            logger.info("clearing_all_storage_caches")
            _storages.clear()


def _allowed_file_prefix(
    db_path: str | None = None,
    allowed_file_prefix: str | None = None,
) -> str | None:
    """Determine the file prefix this tool call may access."""
    if allowed_file_prefix is not None:
        return allowed_file_prefix
    return settings.GORULES_ALLOWED_FILE_PREFIX


def _filter_file_names(
    file_names: list[str],
    db_path: str | None = None,
    allowed_file_prefix: str | None = None,
) -> list[str]:
    """Filter file names to the configured allowed prefix."""
    prefix = _allowed_file_prefix(db_path, allowed_file_prefix)
    if not prefix:
        return file_names

    filtered_files = []
    for file_name in file_names:
        if not file_name.startswith(prefix):
            logger.warning(
                "Filtering out file outside allowed prefix %s: %s", prefix, file_name
            )
            continue
        filtered_files.append(file_name)
    return filtered_files


def _validate_file_access(
    file_name: str,
    db_path: str | None = None,
    allowed_file_prefix: str | None = None,
) -> str | None:
    """Return an access error if a file is outside the configured prefix."""
    prefix = _allowed_file_prefix(db_path, allowed_file_prefix)
    if prefix and not file_name.startswith(prefix):
        return f"Access denied: File must be in {prefix} directory. Got: {file_name}"
    return None


def check_database_status(
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
) -> dict:
    """Check if the configured storage backend exists and has data."""
    backend = db_backend or settings.BUSINESS_RULES_DB_BACKEND
    try:
        storage = get_storage(
            db_path=db_path,
            db_backend=backend,
            storage_scope=storage_scope,
        )
        file_count = storage.count_files()
        index_count = storage.count_search_index_rows()
        database_path = _effective_db_path(db_path, backend)

        return {
            "database_exists": True,
            "database_path": database_path,
            "db_backend": backend,
            "storage_scope": storage_scope or settings.GORULES_STORAGE_SCOPE,
            "file_count": file_count,
            "fts_count": index_count,
            "has_data": file_count > 0,
            "status": "ok" if file_count > 0 else "empty",
        }
    except Exception as e:
        logger.error("error_checking_database_status", error=e, exc_info=True)
        return {
            "database_exists": False,
            "database_path": _effective_db_path(db_path, backend),
            "db_backend": backend,
            "storage_scope": storage_scope or settings.GORULES_STORAGE_SCOPE,
            "file_count": 0,
            "fts_count": 0,
            "has_data": False,
            "status": "error",
            "error": str(e),
        }


def gorules_search_rules(
    query: str,
    limit: int = 10,
    include_content: bool = False,
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
    allowed_file_prefix: str | None = None,
) -> str:
    """Search files using full-text search with optimized output."""
    try:
        limit = min(limit, 20)
        storage = get_storage(db_path, db_backend, storage_scope)
        results, total_count = storage.search(query, limit=limit)

        formatted_results = []
        prefix = _allowed_file_prefix(db_path, allowed_file_prefix)
        for row in results:
            file_name = row["file_name"]
            if prefix and not file_name.startswith(prefix):
                logger.warning(
                    "gorules_search.filter_file_outside_prefix",
                    prefix=prefix,
                    file_name=file_name,
                )
                continue

            content = clean_stored_optimized_content(row["optimized_content"])
            nodes_info = _extract_nodes_summary(content)

            result = {
                "file_name": file_name,
                "relevance_score": row.get("rank"),
                "nodes_summary": nodes_info,
            }

            if include_content:
                result["optimized_content"] = content

            formatted_results.append(result)

        response = {
            "query": query,
            "count": len(formatted_results),
            "total_matches": total_count,
            "limit": limit,
            "include_content": include_content,
            "results": formatted_results,
        }

        if not include_content:
            response["tip"] = (
                "Use gorules_get_node_from_file() to get specific nodes or gorules_query_decision_table() to query specific rules"
            )

        return json.dumps(response, indent=2)

    except Exception as e:  # noqa: BLE001
        logger.error("error_searching_files", error=e, exc_info=True)
        return json.dumps({"error": str(e), "query": query, "count": 0, "results": []})


def gorules_list_files(
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
    allowed_file_prefix: str | None = None,
) -> str:
    """List all file names in the configured storage backend."""
    try:
        storage = get_storage(db_path, db_backend, storage_scope)
        all_files = storage.list_file_names()
        filtered_files = _filter_file_names(all_files, db_path, allowed_file_prefix)
        return json.dumps(
            {"count": len(filtered_files), "files": filtered_files}, indent=2
        )
    except Exception as e:  # noqa: BLE001
        logger.error("error_listing_files", error=e, exc_info=True)
        return json.dumps({"error": str(e), "count": 0, "files": []})


def gorules_list_nodes(
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
    allowed_file_prefix: str | None = None,
) -> str:
    """List all unique node names found in optimized content."""
    _ = allowed_file_prefix
    try:
        storage = get_storage(db_path, db_backend, storage_scope)
        all_content = storage.list_optimized_contents()

        nodes: set[str] = set()
        node_pattern = r"=== NODE: ([^(]+) \("
        for content in all_content:
            if content:
                matches = re.findall(node_pattern, content)
                nodes.update(m.strip() for m in matches)

        nodes_list = sorted(nodes)
        return json.dumps({"count": len(nodes_list), "nodes": nodes_list}, indent=2)
    except Exception as e:  # noqa: BLE001
        logger.error("error_listing_nodes", error=e, exc_info=True)
        return json.dumps({"error": str(e), "count": 0, "nodes": []})


def get_statistics(
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
) -> str:
    """Get database/storage statistics."""
    try:
        storage = get_storage(db_path, db_backend, storage_scope)
        total_files = storage.count_files()
        all_content = storage.list_optimized_contents()

        nodes: set[str] = set()
        node_pattern = r"=== NODE: ([^(]+) \("
        for content in all_content:
            if content:
                matches = re.findall(node_pattern, content)
                nodes.update(m.strip() for m in matches)
        total_nodes = len(nodes)

        return json.dumps(
            {
                "total_files": total_files,
                "total_nodes": total_nodes,
                "db_backend": db_backend or settings.BUSINESS_RULES_DB_BACKEND,
                "storage_scope": storage_scope or settings.GORULES_STORAGE_SCOPE,
            },
            indent=2,
        )
    except Exception as e:  # noqa: BLE001
        logger.error("error_getting_statistics", error=e, exc_info=True)
        return json.dumps({"error": str(e)})


def gorules_get_rules_by_file(
    file_name: str,
    limit: int = 50,
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
    allowed_file_prefix: str | None = None,
) -> str:
    """Get optimized content from a specific file."""
    _ = limit
    try:
        access_error = _validate_file_access(file_name, db_path, allowed_file_prefix)
        if access_error:
            return json.dumps(
                {
                    "file_name": file_name,
                    "error": access_error,
                    "optimized_content": None,
                },
                indent=2,
            )

        storage = get_storage(db_path, db_backend, storage_scope)
        row = storage.get_file(file_name)
        if row:
            return json.dumps(
                {
                    "file_name": row["file_name"],
                    "optimized_content": clean_stored_optimized_content(
                        row["optimized_content"]
                    ),
                },
                indent=2,
            )

        return json.dumps(
            {
                "file_name": file_name,
                "error": "File not found",
                "optimized_content": None,
            },
            indent=2,
        )
    except Exception as e:  # noqa: BLE001
        logger.error("error_getting_file_content", error=e, exc_info=True)
        return json.dumps(
            {"error": str(e), "file_name": file_name, "optimized_content": None}
        )


def gorules_get_rules_by_node(
    node_name: str,
    limit: int = 50,
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
    allowed_file_prefix: str | None = None,
) -> str:
    """Get all files containing a specific node, matched by exact node name.

    Use this tool when you know the exact node name and want to find all files
    that contain it — especially when the name includes underscores (e.g.
    ``example_rule_node``). This storage-backed implementation supports both
    local SQLite and Supabase backends.
    """
    _ = allowed_file_prefix
    try:
        storage = get_storage(db_path, db_backend, storage_scope)
        results = storage.find_files_by_node(node_name, limit=limit)
        formatted_results = [
            {
                "file_name": row["file_name"],
                "optimized_content": clean_stored_optimized_content(
                    row["optimized_content"]
                ),
            }
            for row in results
        ]

        return json.dumps(
            {
                "node_name": node_name,
                "count": len(formatted_results),
                "limit": limit,
                "files": formatted_results,
            },
            indent=2,
        )
    except Exception as e:  # noqa: BLE001
        logger.error("error_getting_files_by_node", error=e, exc_info=True)
        return json.dumps(
            {"error": str(e), "node_name": node_name, "count": 0, "files": []}
        )


# Backwards-compatible alias for older callers.
get_rules_by_node = gorules_get_rules_by_node


def gorules_get_node_from_file(
    file_name: str,
    node_name: str,
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
    allowed_file_prefix: str | None = None,
) -> str:
    """Get a specific node's content from a file without returning the entire file."""
    try:
        access_error = _validate_file_access(file_name, db_path, allowed_file_prefix)
        if access_error:
            return json.dumps(
                {
                    "file_name": file_name,
                    "node_name": node_name,
                    "error": access_error,
                },
                indent=2,
            )

        storage = get_storage(db_path, db_backend, storage_scope)
        row = storage.get_file(file_name)
        if not row:
            return json.dumps(
                {
                    "file_name": file_name,
                    "node_name": node_name,
                    "error": "File not found",
                },
                indent=2,
            )

        optimized_content = clean_stored_optimized_content(row["optimized_content"])
        node_content = _extract_node_content(optimized_content, node_name)

        if node_content is None:
            available_nodes = _extract_nodes_summary(optimized_content)
            return json.dumps(
                {
                    "file_name": file_name,
                    "node_name": node_name,
                    "error": f"Node '{node_name}' not found in file",
                    "available_nodes": [n["name"] for n in available_nodes],
                },
                indent=2,
            )

        table_data = _parse_decision_table_rules(node_content)

        if table_data and table_data["rules"]:
            return json.dumps(
                {
                    "file_name": file_name,
                    "node_name": node_name,
                    "node_type": "decisionTableNode",
                    "inputs": table_data["inputs"],
                    "outputs": table_data["outputs"],
                    "rule_count": table_data["rule_count"],
                    "rules": table_data["rules"][:50],
                    "truncated": table_data["rule_count"] > 50,
                },
                indent=2,
            )

        return json.dumps(
            {
                "file_name": file_name,
                "node_name": node_name,
                "node_content": node_content,
            },
            indent=2,
        )
    except Exception as e:  # noqa: BLE001
        logger.error("error_getting_node_from_file", error=e, exc_info=True)
        return json.dumps(
            {
                "error": str(e),
                "file_name": file_name,
                "node_name": node_name,
            }
        )


def _normalize_col(name: str) -> str:
    """Normalize a column name for case-insensitive, space/underscore-tolerant matching."""
    return name.lower().replace(" ", "_").replace("-", "_")


def gorules_query_decision_table(
    file_name: str,
    node_name: str,
    filter_column: str | None = None,
    filter_value: str | None = None,
    columns: list[str] | None = None,
    limit: int = 50,
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
    allowed_file_prefix: str | None = None,
) -> str:
    """Query and filter rules from a decision table node.

    The filter is applied BEFORE the limit so that rows beyond the first 50
    can still be found.  Column name matching is case-insensitive and treats
    spaces, hyphens, and underscores as equivalent (e.g. "plan_code"
    matches "Plan code").
    """
    try:
        access_error = _validate_file_access(file_name, db_path, allowed_file_prefix)
        if access_error:
            return json.dumps(
                {
                    "file_name": file_name,
                    "node_name": node_name,
                    "error": access_error,
                },
                indent=2,
            )

        storage = get_storage(db_path, db_backend, storage_scope)
        row = storage.get_file(file_name)
        if not row:
            return json.dumps(
                {
                    "file_name": file_name,
                    "node_name": node_name,
                    "error": "File not found",
                },
                indent=2,
            )

        optimized_content = clean_stored_optimized_content(row["optimized_content"])
        node_content = _extract_node_content(optimized_content, node_name)

        if node_content is None:
            available_nodes = _extract_nodes_summary(optimized_content)
            return json.dumps(
                {
                    "file_name": file_name,
                    "node_name": node_name,
                    "error": f"Node '{node_name}' not found in file",
                    "available_nodes": [n["name"] for n in available_nodes],
                },
                indent=2,
            )

        table_data = _parse_decision_table_rules(node_content)

        if table_data is None:
            return json.dumps(
                {
                    "file_name": file_name,
                    "node_name": node_name,
                    "error": "Node is not a decision table or has no rules",
                },
                indent=2,
            )

        all_rules = table_data["rules"]

        if filter_column and filter_value:
            filter_col_norm = _normalize_col(filter_column)
            filter_value_lower = str(filter_value).lower().strip()
            filtered_rules = []
            for rule in all_rules:
                for rule_key in rule:
                    if _normalize_col(rule_key) == filter_col_norm:
                        rule_value = str(rule[rule_key]).lower().strip()
                        if (
                            rule_value == filter_value_lower
                            or filter_value_lower in rule_value
                        ):
                            filtered_rules.append(rule)
                        break
            all_rules = filtered_rules

        total_after_filter = len(all_rules)
        rules = all_rules[:limit]

        if columns:
            col_norms = {_normalize_col(c): c for c in columns}
            projected: list[dict[str, Any]] = []
            for rule in rules:
                filtered_rule: dict[str, Any] = {}
                for rule_key in rule:
                    norm = _normalize_col(rule_key)
                    if norm in col_norms:
                        filtered_rule[col_norms[norm]] = rule[rule_key]
                projected.append(filtered_rule)
            rules = projected

        return json.dumps(
            {
                "file_name": file_name,
                "node_name": node_name,
                "inputs": table_data["inputs"],
                "outputs": table_data["outputs"],
                "total_rules": table_data["rule_count"],
                "total_after_filter": total_after_filter,
                "returned_rules": len(rules),
                "truncated": len(rules) < total_after_filter,
                "filter_applied": {
                    "column": filter_column,
                    "value": filter_value,
                }
                if filter_column
                else None,
                "columns_selected": columns,
                "rules": rules,
            },
            indent=2,
        )
    except Exception as e:  # noqa: BLE001
        logger.error("error_querying_decision_table", error=e, exc_info=True)
        return json.dumps(
            {
                "error": str(e),
                "file_name": file_name,
                "node_name": node_name,
            }
        )


def gorules_list_nodes_in_file(
    file_name: str,
    db_path: str | None = None,
    db_backend: str | None = None,
    storage_scope: str | None = None,
    allowed_file_prefix: str | None = None,
) -> str:
    """List all nodes in a specific file with their types."""
    try:
        access_error = _validate_file_access(file_name, db_path, allowed_file_prefix)
        if access_error:
            return json.dumps(
                {
                    "file_name": file_name,
                    "error": access_error,
                },
                indent=2,
            )

        storage = get_storage(db_path, db_backend, storage_scope)
        row = storage.get_file(file_name)
        if not row:
            return json.dumps(
                {
                    "file_name": file_name,
                    "error": "File not found",
                },
                indent=2,
            )

        nodes = _extract_nodes_summary(
            clean_stored_optimized_content(row["optimized_content"])
        )
        return json.dumps(
            {
                "file_name": file_name,
                "node_count": len(nodes),
                "nodes": nodes,
            },
            indent=2,
        )
    except Exception as e:  # noqa: BLE001
        logger.error("error_listing_nodes_in_file", error=e, exc_info=True)
        return json.dumps(
            {
                "error": str(e),
                "file_name": file_name,
            }
        )


def count_items_in_list(items_json: str) -> str:
    """Count items in a JSON list or array."""
    try:
        data = json.loads(items_json)
        result: dict[str, Any] = {}

        if isinstance(data, list):
            result["total_items"] = len(data)
            result["items"] = data
            result["message"] = f"Counted {len(data)} items in the list"
        elif isinstance(data, dict):
            total_fields = 0
            for key, value in data.items():
                if isinstance(value, list):
                    result[key] = len(value)
                    result[f"{key}_items"] = value
                    total_fields += 1
                elif isinstance(value, int | float):
                    result[key] = value

            if total_fields > 0:
                result["total_fields_with_lists"] = total_fields
                result["message"] = f"Counted items in {total_fields} list field(s)"
            else:
                result["message"] = "No lists found in the provided JSON object"
        else:
            result["error"] = "Input must be a JSON array or object containing arrays"

        return json.dumps(result, indent=2)
    except json.JSONDecodeError as e:
        logger.error("error_parsing_json_for_counting", error=e, exc_info=True)
        return json.dumps(
            {
                "error": f"Invalid JSON format: {str(e)}",
                "message": "Please provide valid JSON string",
            },
            indent=2,
        )
    except Exception as e:  # noqa: BLE001
        logger.error("error_counting_items", error=e, exc_info=True)
        return json.dumps({"error": str(e)}, indent=2)
