"""GitHub Actions tools for triggering and monitoring workflow runs.

Uses the GitHub REST API via httpx — no gh CLI dependency required.
"""

from src.config.settings import settings
from src.tools.github_actions_dispatch import (
    GitHubActionsToolkit,
    truncate_job_log_for_llm,
)

_toolkit = GitHubActionsToolkit(
    agent_label="Release Automation",
    allowed_repo_setting="RELEASE_AUTOMATION_ALLOWED_REPO",
)

_validate_repo = _toolkit.validate_repo
_truncate_job_log_for_llm = truncate_job_log_for_llm
_fetch_workflow_run_jobs = _toolkit._fetch_workflow_run_jobs

trigger_github_workflow = _toolkit.trigger_github_workflow
wait_for_workflow_completion = _toolkit.wait_for_workflow_completion
list_newer_workflow_runs = _toolkit.list_newer_workflow_runs
get_workflow_run_output = _toolkit.get_workflow_run_output
list_repo_workflows = _toolkit.list_repo_workflows
get_repo_workflow_inputs = _toolkit.get_repo_workflow_inputs

__all__ = [
    "settings",
    "trigger_github_workflow",
    "wait_for_workflow_completion",
    "list_newer_workflow_runs",
    "get_workflow_run_output",
    "list_repo_workflows",
    "get_repo_workflow_inputs",
]
