"""Standalone ad-hoc GitHub issue tool for the bughunt agent."""

from __future__ import annotations

from discovery_agent.tools.github import create_github_issue as _create_github_issue


def create_github_issue(
    owner: str,
    repo: str,
    title: str,
    body: str = "",
    labels: list[str] | str | None = None,
    assignees: list[str] | str | None = None,
    screenshot_paths: list[str] | str | None = None,
) -> str:
    """Create a one-off issue; channel scans file through ``extract_bughunt_issues``."""
    return _create_github_issue(
        owner=owner,
        repo=repo,
        title=title,
        body=body,
        labels=labels,
        assignees=assignees,
        screenshot_paths=screenshot_paths,
    )
