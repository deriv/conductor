"""Repo issue tools for the GitHub Project board agent.

``gh_project_item_create`` only makes a *draft* board card. These wrappers expose
real repository issues (via the shared discovery GitHub helpers) with the same
owner allowlist and access checks as the other project-agent write tools.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from discovery_agent.tools.github import (
    assign_github_issue as _assign_github_issue,
)
from discovery_agent.tools.github import (
    close_github_issue as _close_github_issue,
)
from discovery_agent.tools.github import (
    comment_on_github_issue as _comment_on_github_issue,
)
from discovery_agent.tools.github import (
    create_github_issue as _create_github_issue,
)
from discovery_agent.tools.github import (
    create_github_label as _create_github_label,
)
from discovery_agent.tools.github import (
    fetch_github_issue as _fetch_github_issue,
)
from discovery_agent.tools.github import (
    list_github_issues as _list_github_issues,
)
from discovery_agent.tools.github import (
    list_github_labels as _list_github_labels,
)
from discovery_agent.tools.github import (
    upload_screenshot_to_github as _upload_screenshot_to_github,
)
from src.config.settings import settings
from src.logging import get_logger
from src.tools.authz import require_access
from src.tools.github_write_allowed_paths import (
    search_repositories as _search_repositories,
)
from src.utils.github import validate_github_organization

logger = get_logger(__name__)


def _owner_allowlist() -> str:
    return settings.GITHUB_PROJECT_AGENT_ALLOWED_ORGS or settings.ALLOWED_GITHUB_ORGS


def _validate_owner(owner: str) -> str | None:
    """Return an error string when *owner* is not permitted."""
    owner = owner.strip()
    if not owner:
        return "Error: owner is required."
    if not validate_github_organization(
        f"https://github.com/{owner}/_",
        allowed_github_orgs=_owner_allowlist(),
        logger=logger,
    ):
        return (
            f"Error: owner '{owner}' is not in the allowed GitHub org list "
            f"({_owner_allowlist()})."
        )
    return None


def _call(owner: str, fn: Callable[..., str], **kwargs: Any) -> str:
    if err := _validate_owner(owner):
        return err
    return fn(owner=owner, **kwargs)


@require_access(level="write")
def create_github_issue(
    owner: str,
    repo: str,
    title: str,
    body: str = "",
    labels: list[str] | str | None = None,
    assignees: list[str] | str | None = None,
    screenshot_paths: list[str] | str | None = None,
) -> str:
    """Create a real GitHub issue in a repository (not a project-board draft).

    Returns JSON with ``issue_number``, ``html_url``, and ``repository`` on
    success. After creating, add the issue to a board with
    ``gh_project_item_add(url=html_url)`` and set Status via
    ``gh_project_item_edit`` when needed. Pass ``screenshot_paths`` to embed
    screenshots in the issue body. ``labels`` and ``assignees`` accept a list
    or a single username/label string. To assign or label an issue that
    already exists, use ``assign_github_issue``.
    """
    return _call(
        owner,
        _create_github_issue,
        repo=repo,
        title=title,
        body=body,
        labels=labels,
        assignees=assignees,
        screenshot_paths=screenshot_paths,
    )


@require_access(level="write")
def assign_github_issue(
    owner: str,
    repo: str,
    issue_number: int,
    assignees: list[str] | str | None = None,
    labels: list[str] | str | None = None,
) -> str:
    """Add assignees and/or labels to an existing GitHub issue (additive).

    Use after ``create_github_issue`` when assignment or labels were skipped,
    or to update an issue already on a board.
    """
    return _call(
        owner,
        _assign_github_issue,
        repo=repo,
        issue_number=issue_number,
        assignees=assignees,
        labels=labels,
    )


@require_access(level="read")
def list_github_issues(
    owner: str,
    repo: str,
    state: str = "open",
    limit: int = 50,
    labels: list[str] | str | None = None,
    search: str | None = None,
) -> str:
    """List GitHub issues for a repository (optional state/labels/search).

    Call this before ``create_github_issue`` to check for duplicates.
    """
    return _call(
        owner,
        _list_github_issues,
        repo=repo,
        state=state,
        limit=limit,
        labels=labels,
        search=search,
    )


@require_access(level="read")
def fetch_github_issue(owner: str, repo: str, issue_number: int) -> str:
    """Fetch a GitHub issue by number, including comments."""
    return _call(owner, _fetch_github_issue, repo=repo, issue_number=issue_number)


@require_access(level="read")
def list_github_labels(owner: str, repo: str) -> str:
    """List labels defined on a repository. Call before inventing a new label."""
    return _call(owner, _list_github_labels, repo=repo)


@require_access(level="write")
def create_github_label(
    owner: str,
    repo: str,
    name: str,
    color: str | None = None,
    description: str | None = None,
) -> str:
    """Create a repository label if it does not already exist (idempotent)."""
    return _call(
        owner,
        _create_github_label,
        repo=repo,
        name=name,
        color=color,
        description=description,
    )


@require_access(level="write")
def comment_on_github_issue(owner: str, repo: str, issue_number: int, body: str) -> str:
    """Post a comment on a GitHub issue. Fetch the issue first when context is needed."""
    return _call(
        owner,
        _comment_on_github_issue,
        repo=repo,
        issue_number=issue_number,
        body=body,
    )


@require_access(level="write")
def close_github_issue(
    owner: str,
    repo: str,
    issue_number: int,
    state_reason: str = "completed",
    comment: str | None = None,
) -> str:
    """Close a GitHub issue. Does not remove it from a project board."""
    return _call(
        owner,
        _close_github_issue,
        repo=repo,
        issue_number=issue_number,
        state_reason=state_reason,
        comment=comment,
    )


@require_access(level="write")
def upload_screenshot_to_github(file_path: str, owner: str, repo: str) -> str:
    """Upload a screenshot and return a public URL for issue/PR markdown."""
    if err := _validate_owner(owner):
        return err
    return _upload_screenshot_to_github(file_path, owner, repo)


@require_access(level="read")
def search_repositories(
    query: str,
    limit: int = 10,
    include_forks: str = "true",
    owner: str | None = None,
) -> str:
    """Search repositories in an allowlisted org (``gh search repos``).

    Omitting ``owner`` searches the agent's default GitHub org. A bare global
    GitHub search is never run.
    """
    resolved = (owner or settings.GITHUB_PROJECT_AGENT_DEFAULT_OWNER).strip()
    if err := _validate_owner(resolved):
        return err
    return _search_repositories(
        query=query,
        limit=limit,
        include_forks=include_forks,
        owner=resolved,
    )
