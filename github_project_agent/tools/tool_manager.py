"""Tool registration for the GitHub Project agent."""

from src.logging import get_logger
from src.tools.bundles import (
    agent_utilities_bundle,
    combine_tool_bundles,
    github_issue_bundle,
    github_project_bundle,
)

from . import github_issue

logger = get_logger(__name__)


def get_agent_tools() -> list:
    """Return tools for the GitHub Project board agent."""
    tools = combine_tool_bundles(
        github_project_bundle(),
        github_issue_bundle(
            tool_namespace=github_issue,
            extras=[
                github_issue.upload_screenshot_to_github,
                github_issue.search_repositories,
            ],
        ),
        agent_utilities_bundle(),
    )
    logger.info("github_project_agent_tools_registered", count=len(tools))
    return tools
