"""Initialize and manage Release Automation agent tools."""

from src.logging import get_logger
from src.tools.current_date import get_current_date

from .github_actions import (
    get_repo_workflow_inputs,
    get_workflow_run_output,
    list_newer_workflow_runs,
    list_repo_workflows,
    trigger_github_workflow,
    wait_for_workflow_completion,
)
from .testdino import get_testdino_failed_tests

logger = get_logger(__name__)


def get_agent_tools() -> list:
    """Return the list of tools for the Release Automation Agent."""
    agent_tools = [
        list_repo_workflows,
        get_repo_workflow_inputs,
        trigger_github_workflow,
        wait_for_workflow_completion,
        list_newer_workflow_runs,
        get_workflow_run_output,
        get_testdino_failed_tests,
        get_current_date,
    ]
    logger.info(
        "release_automation_agent_tools_configured_total_tools", len=len(agent_tools)
    )
    return agent_tools
