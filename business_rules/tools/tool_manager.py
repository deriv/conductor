"""A module for initializing and managing agent tools."""

import src.tools.github_write_allowed_paths as github_tools
from src.logging import get_logger
from src.tools.async_offload import offload_sync_tool
from src.tools.bundles import (
    agent_utilities_bundle,
    combine_tool_bundles,
    documentation_bundle,
    filesystem_write_bundle,
    github_write_bundle,
)
from src.tools.command_line_allowed_paths import create_run_command_with_pr_redirect
from src.tools.rag_gorules import search_gorules_documentation

from .zen_engine import validate_project, validate_rules_file

logger = get_logger(__name__)
# Keep sync for tests/imports; ADK registration uses the offloaded variant below.
run_command = create_run_command_with_pr_redirect(
    github_tools.create_pull_request,
    github_tools.update_pull_request_description,
)


def get_agent_tools() -> list:
    """Initialize and return a list of tools for the agent.

    This function configures and aggregates all the necessary tools,
    including standard tools and MCPToolsets for GitHub and filesystem operations.

    Returns:
        list: A list of configured tools.

    """
    agent_tools = combine_tool_bundles(
        github_write_bundle(),
        filesystem_write_bundle(),
        [
            offload_sync_tool(validate_rules_file),
            offload_sync_tool(validate_project),
            offload_sync_tool(run_command),
        ],
        documentation_bundle(offload_sync_tool(search_gorules_documentation)),
        agent_utilities_bundle(),
    )

    try:
        tool_names = [
            getattr(tool, "name", None)
            or getattr(tool, "__name__", None)
            or type(tool).__name__
            for tool in agent_tools
        ]
        logger.info("registering_tools", len=len(tool_names), tool_names=tool_names)
    except Exception as e:
        logger.warning("could_not_log_tool_names", error=e)

    return agent_tools
