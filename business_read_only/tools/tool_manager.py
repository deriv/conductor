"""Tool manager for the read-only business rules agent."""

from collections.abc import Callable
from functools import wraps

from src.logging import get_logger
from src.tools.bundles import agent_utilities_bundle
from src.tools.go_rules_client.tool_manager import (
    get_agent_tools as get_gorules_agent_tools,
)

from .db_queries import (
    count_items_in_list,
    gorules_get_node_from_file,
    gorules_get_rules_by_file,
    gorules_get_rules_by_node,
    gorules_list_files,
    gorules_list_nodes,
    gorules_list_nodes_in_file,
    gorules_query_decision_table,
    gorules_search_rules,
)

logger = get_logger(__name__)


def bind_storage_config(
    func: Callable,
    storage_scope: str,
    allowed_file_prefix: str,
) -> Callable:
    """Create a wrapper function that binds Supabase storage scope to a tool."""

    @wraps(func)
    def wrapper(*args, **kwargs):
        kwargs["db_backend"] = "supabase"
        kwargs["storage_scope"] = storage_scope
        kwargs["allowed_file_prefix"] = allowed_file_prefix
        return func(*args, **kwargs)

    return wrapper


def get_agent_tools(
    project_id: str,
    storage_scope: str = "gorules",
    allowed_file_prefix: str = "rules/version1/",
) -> list:
    """Initialize and return read-only GoRules tools backed by Supabase.

    The rule-reading tools only need the Supabase index. The GoRules release
    tools are added when *project_id* (``GORULES_PROJECT_ID``) is set.
    """
    logger.info(
        "business_read_only.creating_tools",
        db_backend="supabase",
        storage_scope=storage_scope,
        allowed_file_prefix=allowed_file_prefix,
    )

    agent_tools = [
        bind_storage_config(
            gorules_search_rules,
            storage_scope,
            allowed_file_prefix,
        ),
        bind_storage_config(
            gorules_get_rules_by_node,
            storage_scope,
            allowed_file_prefix,
        ),
        bind_storage_config(
            gorules_list_files,
            storage_scope,
            allowed_file_prefix,
        ),
        bind_storage_config(
            gorules_list_nodes,
            storage_scope,
            allowed_file_prefix,
        ),
        bind_storage_config(
            gorules_get_rules_by_file,
            storage_scope,
            allowed_file_prefix,
        ),
        bind_storage_config(
            gorules_get_node_from_file,
            storage_scope,
            allowed_file_prefix,
        ),
        bind_storage_config(
            gorules_query_decision_table,
            storage_scope,
            allowed_file_prefix,
        ),
        bind_storage_config(
            gorules_list_nodes_in_file,
            storage_scope,
            allowed_file_prefix,
        ),
        count_items_in_list,
        *agent_utilities_bundle(),
    ]

    if not project_id:
        logger.info("gorules_release_tools_skipped_no_project_id")
    else:
        try:
            gorules_release_tools = get_gorules_agent_tools(project_id=project_id)
            agent_tools.extend(gorules_release_tools)
            logger.info(
                f"Added project-scoped GoRules release tools for project: {project_id}"
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("could_not_initialize_gorules_release_tools", error=e)

    try:
        tool_names = [getattr(tool, "__name__", str(tool)) for tool in agent_tools]
        logger.info("registering_tools", len=len(tool_names), tool_names=tool_names)
        logger.info(
            "database_scoped_tools_bound",
            db_backend="supabase",
            storage_scope=storage_scope,
        )
        if project_id:
            logger.info("gorules_release_tools_bound", project_id=project_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("could_not_log_tool_names", error=e)

    return agent_tools
