"""Database query tools for BuildShip workflows.

The public tool functions in this module are intentionally stable. Internally
they route through a storage abstraction that supports the existing local
SQLite database and a Supabase/Postgres backend.
"""

import json
import threading
from typing import Any

from src.logging import get_logger

from ..config.settings import settings
from ..data_ingestor import BuildShipIngestor
from ..storage import (
    BuildShipWorkflowStorage,
    build_storage,
    extract_nodes_summary,
)

logger = get_logger(__name__)

# Storage cache: shared across the process. Keyed by backend/branch.
_storages: dict[tuple[str, str], BuildShipWorkflowStorage] = {}
_storages_lock = threading.Lock()
# Current branch for this module
_current_branch: str | None = None


def _extract_nodes_summary(optimized_content: str) -> list[dict[str, str]]:
    """Extract summary of nodes from optimized workflow content.

    Args:
        optimized_content: The optimized content string

    Returns:
        List of dicts with node info

    """
    return extract_nodes_summary(optimized_content)


def get_ingestor(branch: str | None = None) -> BuildShipIngestor:
    """Get the BuildShipIngestor instance for the specified branch.

    Args:
        branch: BuildShip branch/environment. If None, uses current branch or default

    Returns:
        BuildShipIngestor instance for the specified branch

    Raises:
        ValueError: If branch is not in the supported branches list
        RuntimeError: If branch is supported but not available/initialized

    """
    storage = get_storage(branch=branch, db_backend="sqlite")
    ingestor = getattr(storage, "ingestor", None)
    if not isinstance(ingestor, BuildShipIngestor):
        raise TypeError("Configured storage does not expose a SQLite BuildShipIngestor")
    return ingestor


def _effective_branch(branch: str | None = None) -> str:
    """Return the active BuildShip branch for a tool call."""
    global _current_branch  # noqa: PLW0602

    effective_branch = branch or _current_branch or "your-service-production"

    supported = settings.buildship_supported_branches_list
    if supported and effective_branch not in supported:
        raise ValueError(
            f"Unknown branch '{effective_branch}'. "
            f"Supported branches: {', '.join(supported)}"
        )

    return effective_branch


def get_storage(
    branch: str | None = None,
    db_backend: str | None = None,
) -> BuildShipWorkflowStorage:
    """Get a cached storage backend for the requested branch."""
    effective_branch = _effective_branch(branch)
    backend = (db_backend or settings.BUILDSHIP_DB_BACKEND).lower().strip()
    key = (backend, effective_branch)

    with _storages_lock:
        if key not in _storages:
            logger.info(
                "Creating BuildShip workflow storage: backend=%s branch=%s",
                backend,
                effective_branch,
            )
            _storages[key] = build_storage(
                branch=effective_branch,
                db_backend=backend,
                db_base_path=settings.BUILDSHIP_DB_BASE_PATH,
            )
        return _storages[key]


def set_current_branch(branch: str) -> None:
    """Set the current branch for subsequent queries.

    Args:
        branch: BuildShip branch/environment to make the new default.

    Returns:
        None.

    """
    global _current_branch  # noqa: PLW0603

    supported_branches = settings.buildship_supported_branches_list
    if branch not in supported_branches:
        logger.warning(
            "branch_not_in_supported_list",
            branch=branch,
            supported_branches=supported_branches,
        )

    _current_branch = branch
    logger.info("current_branch_set_to", branch=branch)


def clear_ingestors(branch: str | None = None) -> None:
    """Clear cached storage/ingestor instances.

    Args:
        branch: Optional branch to clear. If ``None``, clears all cached
            ingestors.

    Returns:
        None.

    """
    global _storages  # noqa: PLW0603

    with _storages_lock:
        if branch:
            logger.info("clearing_storage_cache_for_branch", branch=branch)
            _storages = {
                key: value for key, value in _storages.items() if key[1] != branch
            }
        else:
            logger.info("clearing_all_storage_caches")
            _storages.clear()


def check_database_status(
    branch: str | None = None,
    db_backend: str | None = None,
) -> dict:
    """Check if the configured storage backend exists and has data.

    Args:
        branch: Optional BuildShip branch/environment

    Returns:
        Dictionary with status information

    """
    backend = db_backend or settings.BUILDSHIP_DB_BACKEND
    effective_branch = branch or _current_branch or "your-service-production"
    try:
        storage = get_storage(branch=branch, db_backend=backend)
        workflow_count = storage.count_workflows()
        index_count = storage.count_search_index_rows()
        database_path = getattr(storage, "db_path", settings.BUILDSHIP_DB_BASE_PATH)

        return {
            "database_exists": True,
            "database_path": database_path,
            "db_backend": backend,
            "branch": _effective_branch(branch),
            "workflow_count": workflow_count,
            "fts_count": index_count,
            "has_data": workflow_count > 0,
            "status": "ok" if workflow_count > 0 else "empty",
        }
    except Exception as e:
        logger.error("error_checking_database_status", error=e, exc_info=True)
        return {
            "database_exists": False,
            "branch": effective_branch,
            "db_backend": backend,
            "database_path": f"buildship_workflows_{effective_branch}.db",
            "workflow_count": 0,
            "fts_count": 0,
            "has_data": False,
            "status": "error",
            "error": str(e),
        }


def buildship_search_workflows(
    query: str,
    limit: int = 10,
    include_content: bool = False,
    branch: str | None = None,
    db_backend: str | None = None,
) -> str:
    """Search BuildShip workflows using full-text search.

    This tool performs a full-text search across all BuildShip workflow files.
    By default, it returns only workflow names and metadata for efficiency.
    Use include_content=True to get full optimized workflow content.

    Args:
        query: Search query text (e.g., "supabase", "authentication", "API endpoint")
        limit: Maximum number of results to return (default: 10, max: 20)
        include_content: If True, includes full optimized_content (can be large)
        branch: Optional BuildShip branch/environment (e.g., 'your-service-production', 'your-service-staging')

    Returns:
        JSON string with search results

    """
    try:
        # Cap the limit to prevent excessive output
        limit = min(limit, 20)

        storage = get_storage(branch=branch, db_backend=db_backend)
        results, total_count = storage.search(query, limit=limit)

        formatted_results = []
        for row in results:
            # Extract node summary
            content = row["optimized_content"]
            nodes_info = _extract_nodes_summary(content)

            result = {
                "file_name": row["file_name"],
                "workflow_name": row["workflow_name"],
                "workflow_id": row["workflow_id"],
                "relevance_score": row["rank"] if "rank" in row.keys() else None,
                "nodes_summary": nodes_info,
                "node_count": len(nodes_info),
            }

            # Only include full content if explicitly requested
            if include_content:
                result["optimized_content"] = content

            formatted_results.append(result)

        response = {
            "query": query,
            "branch": _effective_branch(branch),
            "count": len(formatted_results),
            "total_matches": total_count,
            "limit": limit,
            "include_content": include_content,
            "results": formatted_results,
        }

        if not include_content:
            response["tip"] = (
                "Use buildship_get_workflow() to get specific workflow details"
            )

        return json.dumps(response, indent=2)

    except Exception as e:  # noqa: BLE001
        logger.error("error_searching_workflows", error=e, exc_info=True)
        return json.dumps({"error": str(e), "query": query, "count": 0, "results": []})


def buildship_list_workflows(
    branch: str | None = None,
    db_backend: str | None = None,
) -> str:
    """List all BuildShip workflow names in the database for a specific branch.

    Args:
        branch: Optional BuildShip branch/environment

    Returns:
        JSON string with list of all workflows

    """
    try:
        storage = get_storage(branch=branch, db_backend=db_backend)
        workflows = storage.list_workflows()
        return json.dumps({"count": len(workflows), "workflows": workflows}, indent=2)
    except Exception as e:  # noqa: BLE001
        logger.error("error_listing_workflows", error=e, exc_info=True)
        return json.dumps({"error": str(e), "count": 0, "workflows": []})


def buildship_get_workflow(
    file_name: str,
    branch: str | None = None,
    db_backend: str | None = None,
) -> str:
    """Get full optimized content from a specific BuildShip workflow file.

    Args:
        file_name: Name of the workflow file
        branch: Optional BuildShip branch/environment

    Returns:
        JSON string with optimized workflow content

    """
    try:
        storage = get_storage(branch=branch, db_backend=db_backend)
        row = storage.get_workflow(file_name)
        if row:
            nodes_info = _extract_nodes_summary(row["optimized_content"])
            return json.dumps(
                {
                    "file_name": row["file_name"],
                    "workflow_name": row["workflow_name"],
                    "workflow_id": row["workflow_id"],
                    "node_count": len(nodes_info),
                    "nodes_summary": nodes_info,
                    "optimized_content": row["optimized_content"],
                },
                indent=2,
            )

        return json.dumps(
            {
                "file_name": file_name,
                "error": "Workflow not found",
                "optimized_content": None,
            },
            indent=2,
        )
    except Exception as e:  # noqa: BLE001
        logger.error("error_getting_workflow", error=e, exc_info=True)
        return json.dumps(
            {"error": str(e), "file_name": file_name, "optimized_content": None}
        )


def get_statistics(
    branch: str | None = None,
    db_backend: str | None = None,
) -> str:
    """Get database statistics for BuildShip workflows.

    Args:
        branch: Optional BuildShip branch/environment

    Returns:
        JSON string with database statistics

    """
    try:
        storage = get_storage(branch=branch, db_backend=db_backend)
        total_workflows = storage.count_workflows()
        all_content = storage.list_optimized_contents()

        total_nodes = 0
        for content in all_content:
            nodes_info = _extract_nodes_summary(content)
            total_nodes += len(nodes_info)

        return json.dumps(
            {
                "total_workflows": total_workflows,
                "total_nodes": total_nodes,
                "db_backend": db_backend or settings.BUILDSHIP_DB_BACKEND,
                "branch": _effective_branch(branch),
            },
            indent=2,
        )
    except Exception as e:  # noqa: BLE001
        logger.error("error_getting_statistics", error=e, exc_info=True)
        return json.dumps({"error": str(e)})


def count_items_in_list(items_json: str) -> str:
    """Count items in a JSON list or array.

    This tool helps with accurate counting of items, which language models sometimes struggle with.

    Args:
        items_json: JSON string containing a list/array to count

    Returns:
        JSON string with counts for each list found

    """
    try:
        data = json.loads(items_json)

        result: dict[str, Any] = {}

        # If it's a list directly
        if isinstance(data, list):
            result["total_items"] = len(data)
            result["items"] = data
            result["message"] = f"Counted {len(data)} items in the list"

        # If it's a dict with lists inside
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
