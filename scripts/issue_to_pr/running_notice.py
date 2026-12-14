"""Post a 'this stage is running' comment on the source GitHub issue."""

from __future__ import annotations

import os
import re

import httpx

from src.logging import get_logger

logger = get_logger(__name__)

API_BASE = "https://api.github.com"
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

STAGE_TITLES = {
    "issue_to_spec": "Issue-to-Spec",
    "spec_to_pr": "Spec-to-PR",
    "verifier": "Verifier",
}


def current_github_run_url() -> str | None:
    server = os.getenv("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    repo = os.getenv("GITHUB_REPOSITORY")
    run_id = os.getenv("GITHUB_RUN_ID")
    if repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return None


def build_running_comment(stage: str, *, run_url: str | None = None) -> str:
    title = STAGE_TITLES[stage]
    lines = [
        f"**Conductor {title}** — running",
        "",
        f"{title} is running for this issue.",
    ]
    url = current_github_run_url() if run_url is None else run_url
    if url:
        lines.extend(["", f"[View workflow run]({url})"])
    return "\n".join(lines)


def post_running_comment(
    token: str,
    repository: str,
    issue_number: int,
    stage: str,
    *,
    run_url: str | None = None,
) -> None:
    """Advisory: a failed comment must not fail the run that is already starting."""
    if stage not in STAGE_TITLES:
        return
    if not token or issue_number < 1:
        return
    if not _REPO.fullmatch(repository) or ".." in repository:
        return
    body = build_running_comment(stage, run_url=run_url)
    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                f"{API_BASE}/repos/{repository}/issues/{issue_number}/comments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                json={"body": body},
            )
            resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001 — advisory notice
        logger.warning(
            "running_comment_failed",
            stage=stage,
            repository=repository,
            issue=issue_number,
            error=str(exc),
        )
