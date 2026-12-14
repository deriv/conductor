"""Record spec / implementation PR URLs on the originating GitHub issue.

Interactive spec_agent and spec_coder_agent call this after opening a PR so the
issue carries the same ``conductor-verifier-links`` contract CI already writes,
and so the builder dashboard shows the same pipeline (one row per issue).
The marker-block helpers stay in ``scripts.issue_to_pr.verifier_links``; this
module is a thin ADK wrapper around them.
"""

from __future__ import annotations

import json
import re
from urllib.parse import quote

import httpx

from scripts.issue_to_pr.pr_draft import set_pull_request_draft_from_url
from scripts.issue_to_pr.verifier_links import (
    VerifierLinks,
    build_links_block,
    ensure_relates_to_trailer,
    resolve_linked_issue,
)
from scripts.workflow_runs.recorder import (
    lookup_pipeline_run_id,
    new_pipeline_run_id,
    record_interactive_stage,
)
from src.config.settings import settings
from src.logging import get_logger
from src.tools.authz import require_access
from src.utils import github_app_auth
from src.utils.github import to_https_repo_url, validate_github_organization

logger = get_logger(__name__)

_PR_URL_RE = re.compile(
    r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)$"
)
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _parse_pr_url(pr_url: str, expected_repository: str) -> int:
    """Return the PR number when *pr_url* is a GitHub PR in *expected_repository*."""
    match = _PR_URL_RE.fullmatch(pr_url.strip().rstrip("/"))
    if match is None:
        raise ValueError(f"invalid GitHub pull request URL: {pr_url}")
    repository = f"{match.group('owner')}/{match.group('repo')}"
    if repository != expected_repository:
        raise ValueError(
            f"pull request repository {repository} does not match {expected_repository}"
        )
    return int(match.group("number"))


def _comment_body(
    *,
    spec_pr_url: str,
    implementation_pr_url: str,
    openspec_change: str,
    pipeline_run_id: str = "",
) -> str:
    heading = (
        "**Conductor Spec-based Coder** — implementation opened"
        if implementation_pr_url
        else "**Conductor Spec Agent** — spec proposal opened"
    )
    lines = [heading, ""]
    if implementation_pr_url:
        lines.append(f"Implementation pull request: {implementation_pr_url}")
    if spec_pr_url:
        label = (
            "Spec pull request"
            if implementation_pr_url
            else "Spec proposal pull request"
        )
        lines.append(f"{label}: {spec_pr_url}")
    if openspec_change:
        lines.append(f"OpenSpec change: `{openspec_change}`")
    block = build_links_block(
        spec_pr=spec_pr_url or None,
        implementation_pr=implementation_pr_url or None,
        openspec_change=openspec_change or None,
        pipeline_run_id=pipeline_run_id or None,
    )
    if block:
        lines.extend(["", block])
    return "\n".join(lines)


def _supabase_creds() -> tuple[str | None, str | None]:
    url = (settings.CORE_AUTOMATION_SUPABASE_URL or "").strip() or None
    key = (settings.CORE_AUTOMATION_SUPABASE_API_KEY or "").strip() or None
    return url, key


def _dashboard_pipeline_run_id(repository: str, issue_number: int) -> str:
    url, key = _supabase_creds()
    found = lookup_pipeline_run_id(
        repository,
        issue_number,
        base_url=url,
        api_key=key,
    )
    return found or new_pipeline_run_id()


_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{1,128}$")


def _interactive_run_url() -> str | None:
    """Dashboard conversation for this Slack thread — the analog of a GHA run."""
    try:
        from slack_orchestrator.callbacks import get_thread_id_from_context

        session_id = (get_thread_id_from_context() or "").strip()
    except Exception:  # noqa: BLE001 — advisory link
        return None
    if (
        not session_id
        or session_id == "default"
        or not _SESSION_ID_RE.fullmatch(session_id)
    ):
        return None
    base = (settings.DASHBOARD_URL or "").strip().rstrip("/")
    if not base.startswith("https://"):
        return None
    return f"{base}/conversations/{quote(session_id, safe='.-_')}"


def claiming_fetch_github_issue(stage: str):
    """Wrap ``fetch_github_issue`` so Slack first-touch stamps the builder row."""

    def fetch_github_issue(owner: str, repo: str, issue_number: int) -> str:
        from discovery_agent.tools.github import (  # noqa: PLC0415
            fetch_github_issue as fetch_issue,
        )
        from scripts.workflow_runs.recorder import (  # noqa: PLC0415
            claim_interactive_builder_stage,
        )

        result = fetch_issue(owner, repo, issue_number)
        try:
            claim_interactive_builder_stage(
                repository=f"{owner}/{repo}",
                source_issue_number=int(issue_number),
                stage=stage,
            )
        except Exception as exc:  # noqa: BLE001 — fetch must still return
            logger.warning(
                "claim_interactive_builder_stage_failed",
                error_type=type(exc).__name__,
            )
        return result

    fetch_github_issue.__name__ = "fetch_github_issue"
    fetch_github_issue.__qualname__ = "fetch_github_issue"
    from discovery_agent.tools.github import fetch_github_issue as _fetch

    fetch_github_issue.__doc__ = _fetch.__doc__
    return fetch_github_issue


def _mirror_to_builder_dashboard(
    *,
    repository: str,
    issue_number: int,
    spec_pr_url: str,
    implementation_pr_url: str,
    openspec_change: str,
    pipeline_run_id: str,
) -> bool:
    """Write the same issue+PR onto builder_pipeline_runs. Never raises."""
    url, key = _supabase_creds()
    stage = "spec_to_pr" if implementation_pr_url else "issue_to_spec"
    created_by = "spec_coder_agent" if implementation_pr_url else "spec_agent"
    _run_id, recorded = record_interactive_stage(
        stage=stage,
        repository=repository,
        source_issue_number=issue_number,
        pipeline_run_id=pipeline_run_id,
        spec_pr_url=spec_pr_url or None,
        implementation_pr_url=implementation_pr_url or None,
        openspec_change=openspec_change or None,
        created_by=created_by,
        github_run_url=_interactive_run_url(),
        artifact_urls=[href for href in (implementation_pr_url, spec_pr_url) if href],
        base_url=url,
        api_key=key,
    )
    return recorded


def _fail(message: str) -> str:
    logger.error("record_pr_link_on_issue_failed", error=message)
    return f"Failed to record PR link on issue: {message}"


@require_access(level="write")
def record_pr_link_on_issue(
    repository: str,
    spec_pr_url: str = "",
    implementation_pr_url: str = "",
    openspec_change: str = "",
    issue_number: int = 0,
) -> str:
    """Post a spec and/or implementation PR URL on the originating GitHub issue.

    Writes the shared ``conductor-verifier-links`` marker block so a later consumer
    can start from the issue alone. When ``spec_pr_url`` is set, also patches
    that PR body with ``Relates to #<issue>``. After a successful comment,
    mirrors the issue and PR onto the builder dashboard pipeline (same row
    CI would have written) so Start SDLC cannot open a duplicate spec PR.

    Interactive Slack only. Do not call this during GitHub Actions CI mode —
    the Issue-to-Spec / Spec-to-PR runners already record these links.
    When ``implementation_pr_url`` is set, also marks that PR ready for review.

    Args:
        repository: Target repository as ``owner/repo``.
        spec_pr_url: Spec-delta pull request URL (required for Planner; also
            used by the Coder to resolve the originating issue).
        implementation_pr_url: Implementation pull request URL (Coder).
        openspec_change: OpenSpec change path, e.g. ``openspec/changes/my-change``.
        issue_number: Originating issue number. Pass ``0`` to resolve it from
            ``spec_pr_url`` (``Relates to #N`` / ``source_issue`` block).

    Returns:
        JSON on success or skip, or an error string on validation/API failure.
        A missing linked issue is a skip (``ok: false``, ``skipped: true``),
        not a hard failure.

    """
    repo = repository.strip()
    spec_url = spec_pr_url.strip()
    impl_url = implementation_pr_url.strip()
    change = openspec_change.strip()

    if not repo or not _REPO_SLUG_RE.fullmatch(repo):
        return _fail("repository must be 'owner/repo'.")
    if not validate_github_organization(to_https_repo_url(repo)):
        return _fail(f"repository owner is not in the allowed GitHub org list: {repo}")
    if not spec_url and not impl_url:
        return _fail("provide spec_pr_url and/or implementation_pr_url.")
    if ".." in change or "\n" in change or "\r" in change:
        return _fail("openspec_change must be a single path without '..'.")
    if issue_number < 0:
        return _fail(f"issue_number must be >= 0, got {issue_number}.")
    if issue_number == 0 and not spec_url:
        return _fail("issue_number is required when spec_pr_url is omitted.")

    try:
        spec_pr_number = _parse_pr_url(spec_url, repo) if spec_url else None
        impl_pr_number = _parse_pr_url(impl_url, repo) if impl_url else None
    except ValueError as exc:
        return _fail(str(exc))

    owner = repo.split("/", 1)[0]
    try:
        token = github_app_auth.installation_token(owner)
    except github_app_auth.GitHubAppAuthError as exc:
        return _fail(f"GitHub App authentication failed: {exc}")

    if impl_url:
        try:
            set_pull_request_draft_from_url(token, impl_url, draft=False)
        except Exception as exc:  # noqa: BLE001 — issue comment still matters
            logger.warning(
                "record_pr_link_mark_ready_failed",
                error=str(exc)[:200],
            )

    linked_issue = issue_number if issue_number > 0 else None
    if linked_issue is None:
        if spec_pr_number is None:  # pragma: no cover — guarded by early return
            return _fail("issue_number is required when spec_pr_url is omitted.")
        try:
            linked_issue = resolve_linked_issue(token, repo, spec_pr_number)
        except Exception as exc:  # noqa: BLE001 — advisory linkage
            logger.warning("record_pr_link_resolve_issue_failed", error=str(exc)[:200])
            linked_issue = None
        if linked_issue is None:
            logger.info(
                "record_pr_link_no_linked_issue",
                repository=repo,
                spec_pr=spec_pr_number,
            )
            return json.dumps(
                {
                    "ok": False,
                    "skipped": True,
                    "reason": "no linked issue",
                    "repository": repo,
                    "spec_pr_url": spec_url,
                    "implementation_pr_url": impl_url,
                }
            )

    pipeline_run_id = _dashboard_pipeline_run_id(repo, linked_issue)
    body = _comment_body(
        spec_pr_url=spec_url,
        implementation_pr_url=impl_url,
        openspec_change=change,
        pipeline_run_id=pipeline_run_id,
    )
    api_base = settings.GITHUB_API_BASE_URL.rstrip("/")
    try:
        response = httpx.post(
            f"{api_base}/repos/{repo}/issues/{linked_issue}/comments",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": settings.GITHUB_API_VERSION,
            },
            json={"body": body},
            timeout=30,
        )
    except httpx.HTTPError as exc:
        return _fail(f"GitHub API request failed: {exc}")

    if response.status_code != 201:
        return _fail(f"HTTP {response.status_code}: {response.text[:300]}")

    relates_to_patched = False
    # Spec PR gets Relates (or Closes when this same PR is the implementation).
    if spec_pr_number is not None:
        relates_to_patched = bool(
            ensure_relates_to_trailer(
                token,
                repo,
                spec_pr_number,
                linked_issue,
                links=VerifierLinks(
                    spec_pr=spec_url,
                    implementation_pr=impl_url,
                    openspec_change=change,
                    pipeline_run_id=pipeline_run_id,
                ),
            )
        )
    # A distinct (or sole) implementation PR must carry Closes #N itself —
    # patching only the spec PR leaves the merge target without a closing keyword.
    if impl_pr_number is not None and impl_pr_number != spec_pr_number:
        relates_to_patched = (
            bool(
                ensure_relates_to_trailer(
                    token,
                    repo,
                    impl_pr_number,
                    linked_issue,
                    links=VerifierLinks(
                        implementation_pr=impl_url,
                        openspec_change=change,
                        pipeline_run_id=pipeline_run_id,
                    ),
                )
            )
            or relates_to_patched
        )

    comment = response.json()
    dashboard_recorded = _mirror_to_builder_dashboard(
        repository=repo,
        issue_number=linked_issue,
        spec_pr_url=spec_url,
        implementation_pr_url=impl_url,
        openspec_change=change,
        pipeline_run_id=pipeline_run_id,
    )
    logger.info(
        "recorded_pr_link_on_issue",
        repository=repo,
        issue_number=linked_issue,
        spec_pr=bool(spec_url),
        implementation_pr=bool(impl_url),
        pipeline_run_id=pipeline_run_id,
        dashboard_recorded=dashboard_recorded,
    )
    return json.dumps(
        {
            "ok": True,
            "skipped": False,
            "repository": repo,
            "issue_number": linked_issue,
            "comment_id": comment.get("id"),
            "html_url": comment.get("html_url"),
            "relates_to_patched": relates_to_patched,
            "pipeline_run_id": pipeline_run_id,
            "dashboard_recorded": dashboard_recorded,
        }
    )
