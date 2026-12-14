"""A module for initializing and managing review agent tools."""

import src.tools.file_system_review_strict as filesystem_tools
from issue_to_pr_agent.tools.read_repo_skills import (
    list_repository_skills,
    load_repository_skill,
    load_repository_skill_resource,
)
from src.logging import get_logger
from src.tools.async_offload import offload_sync_tool
from src.tools.bundles import (
    agent_utilities_bundle,
    combine_tool_bundles,
    filesystem_readonly_bundle,
    github_review_bundle,
)
from src.tools.github_review import (
    create_code_reviewer_access_validator,
    create_review_github_tools,
)

from .review_instructions import read_claude_review_instructions
from .vulnerability_checker import check_vulnerabilities

logger = get_logger(__name__)
github_tools = create_review_github_tools(create_code_reviewer_access_validator())


def get_agent_tools() -> list:
    """Initialize and return a list of tools for the review agent.

    Returns:
        List of tool functions registered for the code reviewer agent,
        covering PR information, review actions, repository access, file
        system operations, repository review instructions, documentation
        queries, and vulnerability checking.

    """
    agent_tools: list = combine_tool_bundles(
        github_review_bundle(tool_namespace=github_tools),
        [
            read_claude_review_instructions,
            # Repo skill loaders hit code-executor file ops.
            offload_sync_tool(list_repository_skills),
            offload_sync_tool(load_repository_skill),
            offload_sync_tool(load_repository_skill_resource),
        ],
        filesystem_readonly_bundle(tool_namespace=filesystem_tools),
        [check_vulnerabilities],
        agent_utilities_bundle(),
    )
    logger.info("review_agent_tools_configured_total_tools", len=len(agent_tools))
    return agent_tools
