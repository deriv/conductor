"""Force a feature PR draft/ready so spec-only PRs cannot merge."""

from __future__ import annotations

import re

import httpx

from src.github_app.auth import GITHUB_API_VERSION
from src.logging import get_logger

logger = get_logger(__name__)

API_BASE = "https://api.github.com"
PR_URL_PATTERN = re.compile(
    r"https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)"
)
# REST cannot toggle draft state (it 404s/ignores the field); only GraphQL can.
_DRAFT_MUTATIONS = {
    True: "convertPullRequestToDraft",
    False: "markPullRequestReadyForReview",
}


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }


def parse_pull_request_url(pr_url: str) -> tuple[str, int] | None:
    match = PR_URL_PATTERN.search(pr_url or "")
    if not match:
        return None
    return f"{match.group('owner')}/{match.group('repo')}", int(match.group("number"))


def set_pull_request_draft(
    token: str, repository: str, pr_number: int, *, draft: bool
) -> None:
    """Convert *pr_number* to draft or ready. No-op when already in that state."""
    if "/" not in repository:
        raise ValueError(f"Invalid repository: {repository!r}")
    owner, repo = repository.split("/", 1)
    with httpx.Client(timeout=30.0) as client:
        current = client.get(
            f"{API_BASE}/repos/{owner}/{repo}/pulls/{pr_number}",
            headers=_headers(token),
        )
        current.raise_for_status()
        payload = current.json()
        if payload.get("draft") is draft:
            return
        node_id = payload.get("node_id")
        if not node_id:
            raise ValueError(f"No node ID for {repository}#{pr_number}")
        mutation = _DRAFT_MUTATIONS[draft]
        response = client.post(
            f"{API_BASE}/graphql",
            headers=_headers(token),
            json={
                "query": (
                    f"mutation($id: ID!) {{ {mutation}"
                    "(input: {pullRequestId: $id}) { clientMutationId } }"
                ),
                "variables": {"id": node_id},
            },
        )
        response.raise_for_status()
        # UNPROCESSABLE means the PR already raced into the desired state.
        errors = [
            error
            for error in (response.json().get("errors") or [])
            if error.get("type") != "UNPROCESSABLE"
        ]
        if errors:
            raise RuntimeError(f"{mutation} failed: {errors}")
    logger.info(
        "set_pull_request_draft",
        repository=repository,
        pr_number=pr_number,
        draft=draft,
    )


def set_pull_request_draft_from_url(token: str, pr_url: str, *, draft: bool) -> bool:
    parsed = parse_pull_request_url(pr_url)
    if not parsed:
        return False
    repository, pr_number = parsed
    set_pull_request_draft(token, repository, pr_number, draft=draft)
    return True
