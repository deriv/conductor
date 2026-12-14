"""GitHub Project board tools — one ADK tool per allowed ``gh project`` subcommand."""

from __future__ import annotations

import json

from src.config.settings import settings
from src.logging import get_logger
from src.tools.authz import require_access
from src.tools.command_line_allowed_paths import command_failed
from src.tools.command_line_allowed_paths import run_command_blocking as run_command
from src.tools.github_write_allowed_paths import (
    close_pull_request as _close_pull_request,
)
from src.tools.github_write_allowed_paths import (
    create_pull_request as _create_pull_request,
)
from src.tools.github_write_allowed_paths import (
    link_pull_request_to_issue as _link_pull_request_to_issue,
)
from src.tools.github_write_allowed_paths import (
    update_pull_request_description as _update_pull_request_description,
)
from src.utils.github import validate_github_organization

logger = get_logger(__name__)

_PR_LIST_STATES = frozenset({"open", "closed", "merged", "all"})
_PR_VIEW_JSON_FIELDS = (
    "number,title,body,state,isDraft,mergedAt,author,baseRefName,"
    "headRefName,url,labels,assignees,createdAt,updatedAt,"
    "closingIssuesReferences"
)
_PR_LIST_JSON_FIELDS = (
    "number,title,state,isDraft,author,headRefName,baseRefName,url,createdAt,updatedAt"
)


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


def _validate_owner_from_url(url: str) -> str | None:
    """Return an error when the URL's GitHub org is not permitted."""
    if not validate_github_organization(
        url,
        allowed_github_orgs=_owner_allowlist(),
        logger=logger,
    ):
        return (
            f"Error: repository org in '{url}' is not in the allowed GitHub org list "
            f"({_owner_allowlist()})."
        )
    return None


def _validate_repository(repository: str) -> str | None:
    """Return an error when *repository* is invalid or org is not permitted."""
    repository = repository.strip()
    if not repository or "/" not in repository:
        return (
            f"Error: invalid repository format: '{repository}'. Expected 'owner/repo'."
        )
    owner, _, repo = repository.partition("/")
    if not owner or not repo or "/" in repo:
        return (
            f"Error: invalid repository format: '{repository}'. Expected 'owner/repo'."
        )
    return _validate_owner(owner)


def _empty_project_list_hint(owner: str, output: str) -> str:
    """Append a permission hint when gh project list returns zero boards."""
    try:
        data = json.loads(output)
    except json.JSONDecodeError:
        return output
    if data.get("totalCount") or data.get("projects"):
        return output
    return (
        f"{output}\n\n"
        f"Hint: GitHub returned 0 project boards for '{owner}'. "
        "The GitHub App installation likely lacks Organization → Projects "
        "(read/write). Update the App permission and re-accept the install on "
        f"'{owner}' so concurrent users share the App token (do not rely on a "
        "shared PAT). See docs/core_automation/github-app-setup-guide.md"
    )


def _run_gh_project(
    subcommand: str,
    args: list[str],
    *,
    owner: str | None = None,
) -> str:
    command = ["gh", "project", subcommand, *args, "--format", "json"]
    env_vars: dict[str, str] | None = None
    # ponytail: item-edit has no --owner flag; pass org hint for App token minting
    if owner and "--owner" not in args:
        env_vars = {"GITHUB_TARGET_ORG": owner}
    logger.info("gh_project_command", subcommand=subcommand, args=args)
    if env_vars:
        output = run_command(command, env_vars=env_vars)
    else:
        output = run_command(command)
    if command_failed(output):
        logger.error("gh_project_command_failed", subcommand=subcommand, output=output)
        return f"Failed to run gh project {subcommand}: {output}"
    if subcommand == "list" and owner:
        output = _empty_project_list_hint(owner, output)
    return output


def _optional_flag(args: list[str], flag: str, value: str | float | None) -> None:
    if value is not None:
        args.extend([flag, str(value)])


# gh project item-list has no --offset; we fetch offset+limit then slice.
# Cap keeps a single GraphQL walk bounded for concurrent multi-user use.
_MAX_ITEM_LIST_FETCH = 500
_MAX_ITEM_LIST_QUERY_LEN = 256


def _paginate_item_list_json(raw: str, *, offset: int, limit: int) -> str:
    """Slice item-list JSON and attach pagination metadata for the agent."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw

    items = data.get("items")
    if not isinstance(items, list):
        return raw

    total_count = data.get("totalCount")
    if not isinstance(total_count, int):
        total_count = len(items)

    page = items[offset : offset + limit]
    next_offset = offset + len(page)
    has_more = next_offset < total_count and next_offset < _MAX_ITEM_LIST_FETCH
    return json.dumps(
        {
            "items": page,
            "totalCount": total_count,
            "offset": offset,
            "limit": limit,
            "returned": len(page),
            "next_offset": next_offset if has_more else None,
            "has_more": has_more,
        },
        ensure_ascii=False,
    )


@require_access(level="read")
def gh_project_list(owner: str, limit: int = 30, closed: bool = False) -> str:
    """List GitHub Project boards for an owner.

    Runs: gh project list --owner <owner> [-L <limit>] [--closed] --format json
    """
    if err := _validate_owner(owner):
        return err
    args = ["--owner", owner, "-L", str(limit)]
    if closed:
        args.append("--closed")
    return _run_gh_project("list", args, owner=owner)


@require_access(level="read")
def gh_project_view(owner: str, project_number: int) -> str:
    """View a GitHub Project board by number.

    Runs: gh project view <number> --owner <owner> --format json
    """
    if err := _validate_owner(owner):
        return err
    return _run_gh_project("view", [str(project_number), "--owner", owner])


@require_access(level="read")
def gh_project_field_list(owner: str, project_number: int, limit: int = 30) -> str:
    """List fields (columns) on a GitHub Project board.

    Runs: gh project field-list <number> --owner <owner> -L <limit> --format json
    """
    if err := _validate_owner(owner):
        return err
    return _run_gh_project(
        "field-list",
        [str(project_number), "--owner", owner, "-L", str(limit)],
    )


@require_access(level="read")
def gh_project_item_list(
    owner: str,
    project_number: int,
    limit: int = 50,
    offset: int = 0,
    query: str | None = None,
) -> str:
    """List items on a GitHub Project board (offset-paginated).

    Runs: ``gh project item-list <number> --owner <owner> -L <offset+limit>
    [--query <query>]`` then returns items ``[offset:offset+limit]`` with
    pagination metadata (``totalCount``, ``next_offset``, ``has_more``).

    Optional ``query`` is applied server-side before pagination (e.g.
    ``assignee:monalisa``, ``label:bug -status:Merged``). The CLI has no native
    offset; raise ``limit`` (up to totalCount, max 500) for a single full
    fetch, or page with ``offset`` / ``next_offset``.
    """
    if err := _validate_owner(owner):
        return err
    if limit < 1:
        return "Error: limit must be >= 1."
    if offset < 0:
        return "Error: offset must be >= 0."
    if offset >= _MAX_ITEM_LIST_FETCH:
        return (
            f"Error: offset {offset} exceeds max fetchable items "
            f"({_MAX_ITEM_LIST_FETCH})."
        )

    query_arg: str | None = None
    if query is not None:
        stripped = query.strip()
        if stripped:
            if len(stripped) > _MAX_ITEM_LIST_QUERY_LEN:
                return (
                    f"Error: query must be at most {_MAX_ITEM_LIST_QUERY_LEN} "
                    "characters."
                )
            query_arg = stripped

    fetch_n = min(offset + limit, _MAX_ITEM_LIST_FETCH)
    args = [str(project_number), "--owner", owner, "-L", str(fetch_n)]
    _optional_flag(args, "--query", query_arg)
    raw = _run_gh_project("item-list", args)
    if raw.startswith("Failed to run") or raw.startswith("Error:"):
        return raw
    return _paginate_item_list_json(raw, offset=offset, limit=limit)


@require_access(level="read")
def gh_pr_status(url: str) -> str:
    """Return GitHub pull request state used to place a new board item.

    Runs: gh pr view <url> --json state,isDraft,mergedAt,title,url
    """
    url = url.strip()
    if not url:
        return "Error: url is required."
    if "/pull/" not in url:
        return "Error: url must be a GitHub pull request URL (…/pull/<n>)."
    if err := _validate_owner_from_url(url):
        return err
    command = [
        "gh",
        "pr",
        "view",
        url,
        "--json",
        "state,isDraft,mergedAt,title,url",
    ]
    logger.info("gh_pr_status_command", url=url)
    output = run_command(command)
    if command_failed(output):
        logger.error("gh_pr_status_failed", output=output)
        return f"Failed to run gh pr view: {output}"
    return output


@require_access(level="read")
def gh_pr_view(repository: str, pr_number: int) -> str:
    """Fetch a pull request by repository and number.

    Runs: gh pr view <pr_number> --repo <repository> --json <fields>
    """
    if err := _validate_repository(repository):
        return err
    try:
        pr_number = int(pr_number)
    except (TypeError, ValueError):
        return f"Error: invalid pull request number: '{pr_number}'."
    if pr_number <= 0:
        return f"Error: pull request number must be positive, got {pr_number}."

    command = [
        "gh",
        "pr",
        "view",
        str(pr_number),
        "--repo",
        repository.strip(),
        "--json",
        _PR_VIEW_JSON_FIELDS,
    ]
    logger.info("gh_pr_view_command", repository=repository, pr_number=pr_number)
    output = run_command(command)
    if command_failed(output):
        logger.error("gh_pr_view_failed", output=output)
        return f"Failed to run gh pr view: {output}"
    return output


@require_access(level="read")
def gh_pr_list(
    repository: str,
    limit: int = 30,
    state: str = "open",
) -> str:
    """List pull requests for a repository.

    Runs: gh pr list --repo <repository> -L <limit> --state <state> --json <fields>
    """
    if err := _validate_repository(repository):
        return err
    if limit < 1:
        return "Error: limit must be >= 1."
    normalized_state = state.strip().lower()
    if normalized_state not in _PR_LIST_STATES:
        return f"Error: state must be one of {sorted(_PR_LIST_STATES)}, got '{state}'."

    # Use separate --state <value> args; --state=closed is blocked by command policy.
    command = [
        "gh",
        "pr",
        "list",
        "--repo",
        repository.strip(),
        "-L",
        str(limit),
        "--state",
        normalized_state,
        "--json",
        _PR_LIST_JSON_FIELDS,
    ]
    logger.info(
        "gh_pr_list_command",
        repository=repository,
        limit=limit,
        state=normalized_state,
    )
    output = run_command(command)
    if command_failed(output):
        logger.error("gh_pr_list_failed", output=output)
        return f"Failed to run gh pr list: {output}"
    return output


@require_access(level="write")
def gh_pr_create(
    repository: str,
    base: str = "",
    head: str = "",
    title: str = "",
    body: str = "",
) -> str:
    """Create a same-repo pull request via GitHub App REST (not ``gh pr create``)."""
    if err := _validate_repository(repository):
        return err
    return _create_pull_request(
        repository=repository.strip(),
        base=base,
        head=head,
        title=title,
        body=body,
    )


@require_access(level="write")
def gh_pr_close(repository: str, pr_number: int) -> str:
    """Close a pull request via GitHub App REST (``gh pr close`` is allowlist-blocked)."""
    if err := _validate_repository(repository):
        return err
    return _close_pull_request(repository=repository.strip(), pr_number=pr_number)


@require_access(level="write")
def gh_pr_link_issue(
    repository: str,
    pr_number: int,
    issue_number: int,
    issue_repository: str = "",
) -> str:
    """Link a pull request to an issue (Development sidebar / board Linked PRs).

    Creates a manual closing reference via GitHub GraphQL (works for merged PRs
    and PRs targeting non-default branches) and appends a ``Closes`` keyword to
    the PR body. Pass ``issue_repository`` only when the issue lives in a
    different repo.
    """
    if err := _validate_repository(repository):
        return err
    issue_repo = (issue_repository or repository).strip()
    if err := _validate_repository(issue_repo):
        return err
    return _link_pull_request_to_issue(
        repository=repository.strip(),
        pr_number=pr_number,
        issue_number=issue_number,
        issue_repository=issue_repo,
    )


@require_access(level="write")
def gh_pr_update_description(repository: str, pr_number: int, body: str) -> str:
    """Update a pull request description via GitHub App REST."""
    if err := _validate_repository(repository):
        return err
    return _update_pull_request_description(
        repository=repository.strip(),
        pr_number=pr_number,
        body=body,
    )


@require_access(level="write")
def gh_pr_comment(repository: str, pr_number: int, body: str) -> str:
    """Post a comment on a pull request.

    Runs: gh pr comment <pr_number> --repo <repository> --body <body>
    """
    if err := _validate_repository(repository):
        return err
    try:
        pr_number = int(pr_number)
    except (TypeError, ValueError):
        return f"Error: invalid pull request number: '{pr_number}'."
    if pr_number <= 0:
        return f"Error: pull request number must be positive, got {pr_number}."
    if not body or not body.strip():
        return "Error: comment body cannot be empty."

    command = [
        "gh",
        "pr",
        "comment",
        str(pr_number),
        "--repo",
        repository.strip(),
        "--body",
        body,
    ]
    logger.info("gh_pr_comment_command", repository=repository, pr_number=pr_number)
    output = run_command(command)
    if command_failed(output):
        logger.error("gh_pr_comment_failed", output=output)
        return f"Failed to add comment to pull request: {output}"
    return f"Comment added successfully to PR #{pr_number}"


@require_access(level="write")
def gh_project_item_add(owner: str, project_number: int, url: str) -> str:
    """Add an issue or pull request to a project board.

    Runs: gh project item-add <number> --owner <owner> --url <url> --format json
    """
    if err := _validate_owner(owner):
        return err
    return _run_gh_project(
        "item-add",
        [str(project_number), "--owner", owner, "--url", url],
    )


@require_access(level="write")
def gh_project_item_create(
    owner: str,
    project_number: int,
    title: str,
    body: str = "",
) -> str:
    """Create a draft issue item on a project board.

    Runs: gh project item-create <number> --owner <owner> --title <title> [--body <body>] --format json
    """
    if err := _validate_owner(owner):
        return err
    args = [str(project_number), "--owner", owner, "--title", title]
    if body:
        args.extend(["--body", body])
    return _run_gh_project("item-create", args)


@require_access(level="write")
def gh_project_item_edit(
    owner: str,
    item_id: str,
    project_id: str,
    field_id: str | None = None,
    title: str | None = None,
    body: str | None = None,
    text: str | None = None,
    number: float | None = None,
    date: str | None = None,
    single_select_option_id: str | None = None,
    iteration_id: str | None = None,
    clear: bool = False,
) -> str:
    """Edit a draft issue or update a field value on a project board item.

    Runs: gh project item-edit --id <item_id> --project-id <project_id> [field flags] --format json
    """
    if err := _validate_owner(owner):
        return err
    args = ["--id", item_id, "--project-id", project_id]
    _optional_flag(args, "--field-id", field_id)
    _optional_flag(args, "--title", title)
    _optional_flag(args, "--body", body)
    _optional_flag(args, "--text", text)
    _optional_flag(args, "--number", number)
    _optional_flag(args, "--date", date)
    _optional_flag(args, "--single-select-option-id", single_select_option_id)
    _optional_flag(args, "--iteration-id", iteration_id)
    if clear:
        args.append("--clear")
    return _run_gh_project("item-edit", args, owner=owner)


@require_access(level="write")
def gh_project_item_delete(owner: str, project_number: int, item_id: str) -> str:
    """Remove an item from a project board (does not close the underlying issue).

    Runs: gh project item-delete <number> --owner <owner> --id <item_id> --format json
    """
    if err := _validate_owner(owner):
        return err
    return _run_gh_project(
        "item-delete",
        [str(project_number), "--owner", owner, "--id", item_id],
    )


@require_access(level="write")
def gh_project_item_archive(
    owner: str,
    project_number: int,
    item_id: str,
    undo: bool = False,
) -> str:
    """Archive or unarchive an item on a project board.

    Runs: gh project item-archive <number> --owner <owner> --id <item_id> [--undo] --format json
    """
    if err := _validate_owner(owner):
        return err
    args = [str(project_number), "--owner", owner, "--id", item_id]
    if undo:
        args.append("--undo")
    return _run_gh_project("item-archive", args)


GH_PROJECT_TOOLS: list = [
    gh_project_list,
    gh_project_view,
    gh_project_field_list,
    gh_project_item_list,
    gh_pr_list,
    gh_pr_view,
    gh_pr_status,
    gh_pr_create,
    gh_pr_close,
    gh_pr_link_issue,
    gh_pr_update_description,
    gh_pr_comment,
    gh_project_item_add,
    gh_project_item_create,
    gh_project_item_edit,
    gh_project_item_delete,
    gh_project_item_archive,
]

__all__ = [
    "GH_PROJECT_TOOLS",
    "gh_pr_close",
    "gh_pr_comment",
    "gh_pr_create",
    "gh_pr_link_issue",
    "gh_pr_list",
    "gh_pr_update_description",
    "gh_pr_status",
    "gh_pr_view",
    "gh_project_field_list",
    "gh_project_item_add",
    "gh_project_item_archive",
    "gh_project_item_create",
    "gh_project_item_delete",
    "gh_project_item_edit",
    "gh_project_item_list",
    "gh_project_list",
    "gh_project_view",
]
