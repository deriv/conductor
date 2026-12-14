"""GitHub Actions tools for discovery (workflow dispatch + monitoring)."""

from src.config.settings import settings
from src.tools.github_actions_dispatch import GitHubActionsToolkit

_toolkit = GitHubActionsToolkit(
    agent_label="Discovery",
    allowed_repo_setting="DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS",
)

_validate_repo = _toolkit.validate_repo

list_repo_workflows = _toolkit.list_repo_workflows
get_repo_workflow_inputs = _toolkit.get_repo_workflow_inputs
trigger_github_workflow = _toolkit.trigger_github_workflow
wait_for_workflow_completion = _toolkit.wait_for_workflow_completion
get_workflow_run_output = _toolkit.get_workflow_run_output

__all__ = [
    "settings",
    "list_repo_workflows",
    "get_repo_workflow_inputs",
    "trigger_github_workflow",
    "wait_for_workflow_completion",
    "get_workflow_run_output",
]
