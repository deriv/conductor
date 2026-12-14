"""Preflight checks for the issue-to-PR shared workflow runner."""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

from src.github_app.auth import GITHUB_API_VERSION, github_app
from src.logging import get_logger

logger = get_logger(__name__)

API_BASE = "https://api.github.com"
ISSUE_REF_PATTERN = re.compile(
    r"(?:fixes|closes|resolves|fix|close|resolve)\s+#(\d+)",
    re.IGNORECASE,
)


def refresh_installation_token(repository: str, fallback: str) -> str:
    """Re-mint the installation token for *repository*.

    A workflow mints `GH_TOKEN` before the agent starts and GitHub expires it
    after ~1 hour, but an agent run may take up to the job's 24-hour timeout — so
    every GitHub call made *after* the run has to mint its own token instead of
    reusing the one the runner read at startup. Falls back to that token when the
    App credentials are unavailable (local or manual runs).

    ponytail: a failed mint degrades to the startup token, which may already be
    expired — the caller then fails exactly as it did before. Upgrade path is
    retrying the mint on a 401 response rather than only ahead of the call.
    """
    try:
        return github_app.get_token_for_repo(repository)
    except Exception as exc:  # noqa: BLE001 — best effort; the run still has a token
        logger.warning(
            "github_token_refresh_failed", repository=repository, error=str(exc)
        )
        return fallback


@dataclass(frozen=True)
class IssueContext:
    repository: str
    number: int
    title: str
    body: str
    state: str
    html_url: str
    labels: list[str]
    default_branch: str = ""


@dataclass(frozen=True)
class PreflightResult:
    skip: bool
    reason: str = ""
    existing_pr_url: str = ""


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }


def fetch_repository_default_branch(
    token: str,
    repository: str,
    *,
    client: httpx.Client | None = None,
) -> str:
    """Return the repository default branch from the GitHub REST API."""

    def _fetch(http_client: httpx.Client) -> str:
        resp = http_client.get(
            f"{API_BASE}/repos/{repository}",
            headers=_github_headers(token),
        )
        resp.raise_for_status()
        return str(resp.json().get("default_branch", "")).strip()

    if client is not None:
        return _fetch(client)
    with httpx.Client(timeout=30.0) as http_client:
        return _fetch(http_client)


def fetch_issue_context(token: str, repository: str, number: int) -> IssueContext:
    """Fetch issue metadata from GitHub."""
    with httpx.Client(timeout=30.0) as client:
        resp = client.get(
            f"{API_BASE}/repos/{repository}/issues/{number}",
            headers=_github_headers(token),
        )
        resp.raise_for_status()
        data = resp.json()

    if "pull_request" in data:
        raise RuntimeError(f"{repository}#{number} is a pull request, not an issue.")

    labels = [label.get("name", "") for label in data.get("labels", []) if label]
    default_branch = fetch_repository_default_branch(token, repository)
    return IssueContext(
        repository=repository,
        number=number,
        title=data.get("title", ""),
        body=data.get("body") or "",
        state=data.get("state", "open"),
        html_url=data.get(
            "html_url", f"https://github.com/{repository}/issues/{number}"
        ),
        labels=labels,
        default_branch=default_branch,
    )


def _pr_body_references_issue(body: str | None, issue_number: int) -> bool:
    if not body:
        return False
    for match in ISSUE_REF_PATTERN.finditer(body):
        if int(match.group(1)) == issue_number:
            return True
    if re.search(rf"(?<!\w)#{issue_number}(?!\w)", body):
        return True
    return False


def pull_request_url(pr: dict, repository: str) -> str:
    """URL of a PR payload, falling back to its number when html_url is absent."""
    url = str(pr.get("html_url") or "").strip()
    if url:
        return url
    return f"https://github.com/{repository}/pull/{pr.get('number', '')}"


def open_pr_url_for_issue(
    token: str,
    repository: str,
    issue_number: int,
    *,
    client: httpx.Client | None = None,
) -> str | None:
    """Return the URL of an open PR already referencing the issue, else None."""
    headers = _github_headers(token)

    def _check_with(http_client: httpx.Client) -> str | None:
        page = 1
        while page <= 5:
            pulls_resp = http_client.get(
                f"{API_BASE}/repos/{repository}/pulls",
                headers=headers,
                params={"state": "open", "per_page": 100, "page": page},
            )
            pulls_resp.raise_for_status()
            pulls = pulls_resp.json()
            if not pulls:
                break
            for pr in pulls:
                if _pr_body_references_issue(
                    pr.get("body"), issue_number
                ) or _pr_body_references_issue(pr.get("title"), issue_number):
                    return pull_request_url(pr, repository)
            page += 1

        timeline_resp = http_client.get(
            f"{API_BASE}/repos/{repository}/issues/{issue_number}/timeline",
            headers=headers,
            params={"per_page": 100},
        )
        if timeline_resp.status_code == 200:
            for event in timeline_resp.json():
                if event.get("event") not in {"connected", "cross-referenced"}:
                    continue
                source = event.get("source", {})
                issue = source.get("issue") or source
                if issue.get("pull_request"):
                    return pull_request_url(issue, repository)
        return None

    if client is not None:
        return _check_with(client)

    with httpx.Client(timeout=30.0) as http_client:
        return _check_with(http_client)


def duplicate_pr_skip_reason(issue_number: int, pr_url: str, *, skipping: str) -> str:
    """Skip reason that names the existing PR so it can be opened directly."""
    return (
        f"An open pull request already references issue #{issue_number}: "
        f"{pr_url} — skipping duplicate {skipping}."
    )


def run_preflight(
    issue: IssueContext,
    *,
    skip_if_pr_exists: bool,
    token: str,
) -> PreflightResult:
    """Determine whether the agent run should be skipped."""
    if issue.state.lower() == "closed":
        return PreflightResult(
            skip=True,
            reason=f"Issue #{issue.number} is closed; no PR will be created.",
        )

    existing_pr_url = (
        open_pr_url_for_issue(token, issue.repository, issue.number)
        if skip_if_pr_exists
        else None
    )
    if existing_pr_url is not None:
        return PreflightResult(
            skip=True,
            reason=duplicate_pr_skip_reason(
                issue.number, existing_pr_url, skipping="implementation"
            ),
            existing_pr_url=existing_pr_url,
        )

    return PreflightResult(skip=False)
