"""Tool manager for API Builder Read-Only Agent."""

from collections.abc import Callable
from functools import wraps

from src.tools.bundles import agent_utilities_bundle
from src.tools.rag_buildship import search_buildship_documentation

from .db_queries import (
    buildship_get_workflow,
    buildship_list_workflows,
    buildship_search_workflows,
    count_items_in_list,
    get_statistics,
    set_current_branch,
)


def bind_storage_config(
    func: Callable,
    branch: str,
) -> Callable:
    """Create a wrapper that binds a BuildShip branch to a Supabase-backed tool."""

    @wraps(func)
    def wrapper(*args, **kwargs):
        kwargs["branch"] = branch
        kwargs["db_backend"] = "supabase"
        return func(*args, **kwargs)

    return wrapper


def get_agent_tools(
    branch: str | None = None,
) -> list:
    """Get all tools for the API Builder read-only agent (Supabase-backed)."""
    effective_branch = branch or "your-service-production"
    set_current_branch(effective_branch)

    return [
        bind_storage_config(buildship_search_workflows, effective_branch),
        bind_storage_config(buildship_list_workflows, effective_branch),
        bind_storage_config(buildship_get_workflow, effective_branch),
        bind_storage_config(get_statistics, effective_branch),
        count_items_in_list,
        search_buildship_documentation,
        *agent_utilities_bundle(),
    ]
