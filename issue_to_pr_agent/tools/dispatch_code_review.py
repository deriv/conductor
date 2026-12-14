"""CI dispatch tool for the issue-to-PR workflow."""

import json

import httpx

from src.config.settings import settings
from src.logging import get_logger
from src.tools.github_actions_dispatch import GitHubActionsToolkit
from src.utils import github_app_auth

logger = get_logger(__name__)

_GITHUB_API = "https://api.github.com"
# Prefixes the CI runner uses for its summary comment on the issue.
_RESULT_COMMENT_MARKERS = ("Conductor Issue-to-PR", "Conductor Spec-to-PR")

_toolkit = GitHubActionsToolkit(
    agent_label="Issue-to-PR",
    allowed_repo_setting="ISSUE_TO_PR_CODE_REVIEW_HUB_REPO",
)


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _fetch_run_result_comment(
    repository: str, issue_number: int, since_iso: str | None
) -> str | None:
    """Return the body of the CI runner's summary comment on the issue.

    Fetches comments created at or after *since_iso* (the run start time) so a
    summary from an earlier run on the same issue is never mistaken for this
    run's result. Returns the most recent matching comment, or ``None``.
    """
    org = repository.split("/", 1)[0] if "/" in repository else ""
    token = github_app_auth.resolve_token(org)
    if not token:
        return None

    params: dict = {"per_page": 100}
    if since_iso:
        params["since"] = since_iso

    url = f"{_GITHUB_API}/repos/{repository}/issues/{issue_number}/comments"
    try:
        with httpx.Client() as client:
            response = client.get(
                url, headers=_github_headers(token), params=params, timeout=30
            )
            response.raise_for_status()
    except (httpx.HTTPStatusError, httpx.RequestError) as exc:
        logger.warning("could_not_fetch_issue_comments", repo=repository, error=exc)
        return None

    # Comments come back oldest-first; the last match is the freshest result.
    for comment in reversed(response.json()):
        body = comment.get("body") or ""
        if any(marker in body for marker in _RESULT_COMMENT_MARKERS):
            return body
    return None


def trigger_issue_to_pr_ci(repository: str, issue_number: int) -> str:
    """Dispatch the CI issue-to-PR workflow and return its final result.

    Triggers `ai-issue-to-pr-dispatch.yml` in the hub repository, then **waits
    for the run to finish** and returns the outcome (completed / skipped /
    failed) together with the runner's summary comment and the PR/run URLs.
    The full fix + inline review-fix loop runs without any human interaction.

    Use this in interactive (Slack) sessions instead of implementing the fix
    inline. Present the returned result to the user when the tool completes.

    Args:
        repository: The target repo where the issue lives, e.g. "owner/repo".
        issue_number: The GitHub issue number to fix.

    Returns:
        The run result on success, or an error/timeout string. Either way the
        message is suitable to relay back to the user.

    """
    hub_repo = settings.ISSUE_TO_PR_CODE_REVIEW_HUB_REPO
    raw = _toolkit.trigger_github_workflow(
        repo=hub_repo,
        workflow_id="ai-issue-to-pr-dispatch.yml",
        inputs={
            "repository": repository,
            "issue_number": str(issue_number),
        },
    )

    try:
        dispatch = json.loads(raw)
    except (ValueError, AttributeError):
        return raw  # pass through dispatch errors unchanged

    run_id = dispatch.get("run_id", "")
    run_url = dispatch.get("url", "")
    if not run_id:
        return raw

    completion_raw = _toolkit.wait_for_workflow_completion(
        repo=hub_repo,
        run_id=run_id,
    )

    try:
        completion = json.loads(completion_raw)
    except (ValueError, AttributeError):
        # Timeout or status-fetch error — surface the run URL so it can be tracked.
        return (
            f"CI fix workflow for {repository}#{issue_number} was dispatched but its "
            f"result could not be confirmed.\n{completion_raw}\nTrack it here: {run_url}"
        )

    conclusion = completion.get("conclusion") or "unknown"
    summary = _fetch_run_result_comment(
        repository, issue_number, completion.get("created_at")
    )

    lines = [
        f"CI fix workflow for {repository}#{issue_number} finished "
        f"(conclusion: {conclusion}).",
        f"Run: {run_url or completion.get('url', '')}",
    ]
    if summary:
        lines.append("")
        lines.append(summary.strip())
    else:
        lines.append(
            "No summary comment was found on the issue; open the run for details."
        )
    return "\n".join(lines)
