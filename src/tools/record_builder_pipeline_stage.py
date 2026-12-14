"""Record a verifier / quality-check result onto the builder dashboard.

Interactive web-quality (discovery_agent) calls this after a Slack verify so
the same source issue is not verified twice from the dashboard.
"""

from __future__ import annotations

import json
import re

from scripts.workflow_runs.recorder import STAGES, STATUSES, record_interactive_stage
from src.config.settings import settings
from src.logging import get_logger
from src.tools.authz import require_access
from src.utils.github import to_https_repo_url, validate_github_organization

logger = get_logger(__name__)

_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_GITHUB_URL_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_.\-/\#]+$")
_INTERACTIVE_STAGES = frozenset({"verifier", "quality_check"})
_INTERACTIVE_STATUSES = frozenset({"completed", "failed"})
_SPEC_MATCH_VALUES = frozenset({"", "COMPLETE", "MISMATCH"})
_FEATURE_IMPLEMENTED_VALUES = frozenset({"", "YES", "NO", "N/A"})


def _supabase_creds() -> tuple[str | None, str | None]:
    url = (settings.CORE_AUTOMATION_SUPABASE_URL or "").strip() or None
    key = (settings.CORE_AUTOMATION_SUPABASE_API_KEY or "").strip() or None
    return url, key


def _parse_artifact_urls(raw: str) -> list[str]:
    urls: list[str] = []
    for part in re.split(r"[\s,]+", raw.strip()):
        if _GITHUB_URL_RE.match(part):
            urls.append(part)
        if len(urls) >= 20:
            break
    return urls


def _fail(message: str) -> str:
    logger.error("record_builder_pipeline_stage_failed", error=message)
    return f"Failed to record builder pipeline stage: {message}"


@require_access(level="write")
def record_builder_pipeline_stage(
    repository: str,
    issue_number: int,
    stage: str = "verifier",
    status: str = "completed",
    spec_pr_url: str = "",
    implementation_pr_url: str = "",
    openspec_change: str = "",
    artifact_urls: str = "",
    error_summary: str = "",
    spec_match: str = "",
    feature_implemented: str = "",
) -> str:
    """Write a verifier or quality-check result onto the builder dashboard.

    Reuses the existing pipeline for this source issue when one exists so a
    Slack verify does not fork a second SDLC. Interactive Slack only. Skip
    when this run is a GitHub Actions verifier / web-quality-check-dispatch
    — those runners already record the stage.

    Args:
        repository: Source/fix repo as ``owner/repo``.
        issue_number: Originating source issue (not a filed bug).
        stage: ``verifier`` (spec-driven verify) or ``quality_check``.
        status: ``completed`` or ``failed``.
        spec_pr_url: Spec-delta PR URL when known.
        implementation_pr_url: Implementation PR URL when known.
        openspec_change: OpenSpec change path.
        artifact_urls: Space- or comma-separated GitHub issue/PR URLs
            (out-of-spec bugs filed this run).
        error_summary: Short failure reason when ``status`` is ``failed``.
        spec_match: Verifier trailer value: ``COMPLETE`` or ``MISMATCH``.
        feature_implemented: Verifier trailer value: ``YES``, ``NO``, or ``N/A``.

    Returns:
        JSON on success, or an error string on validation failure.

    """
    repo = repository.strip()
    stage_name = stage.strip()
    status_name = status.strip()
    change = openspec_change.strip()
    spec_match_value = spec_match.strip().upper()
    feature_value = feature_implemented.strip().upper()
    if not repo or not _REPO_SLUG_RE.fullmatch(repo):
        return _fail("repository must be 'owner/repo'.")
    if not validate_github_organization(to_https_repo_url(repo)):
        return _fail(f"repository owner is not in the allowed GitHub org list: {repo}")
    if issue_number < 1:
        return _fail("issue_number must be a positive source-issue number.")
    if stage_name not in _INTERACTIVE_STAGES or stage_name not in STAGES:
        return _fail("stage must be 'verifier' or 'quality_check'.")
    if status_name not in _INTERACTIVE_STATUSES or status_name not in STATUSES:
        return _fail("status must be 'completed' or 'failed'.")
    if ".." in change or "\n" in change or "\r" in change:
        return _fail("openspec_change must be a single path without '..'.")
    if spec_match_value not in _SPEC_MATCH_VALUES:
        return _fail("spec_match must be 'COMPLETE' or 'MISMATCH'.")
    if feature_value not in _FEATURE_IMPLEMENTED_VALUES:
        return _fail("feature_implemented must be 'YES', 'NO', or 'N/A'.")

    url, key = _supabase_creds()
    created_by = (
        "discovery_agent" if stage_name == "quality_check" else "web_quality_verify"
    )
    pipeline_run_id, recorded = record_interactive_stage(
        stage=stage_name,
        status=status_name,
        repository=repo,
        source_issue_number=issue_number,
        spec_pr_url=spec_pr_url.strip() or None,
        implementation_pr_url=implementation_pr_url.strip() or None,
        openspec_change=change or None,
        created_by=created_by,
        artifact_urls=_parse_artifact_urls(artifact_urls),
        error_summary=error_summary.strip() or None,
        dispatch_inputs={
            "repository": repo,
            "issue_number": str(issue_number),
            **({"spec_match": spec_match_value} if spec_match_value else {}),
            **({"feature_implemented": feature_value} if feature_value else {}),
        },
        base_url=url,
        api_key=key,
    )
    logger.info(
        "recorded_builder_pipeline_stage",
        repository=repo,
        issue_number=issue_number,
        stage=stage_name,
        status=status_name,
        pipeline_run_id=pipeline_run_id,
        dashboard_recorded=recorded,
    )
    return json.dumps(
        {
            "ok": recorded,
            "repository": repo,
            "issue_number": issue_number,
            "stage": stage_name,
            "status": status_name,
            "pipeline_run_id": pipeline_run_id,
            "dashboard_recorded": recorded,
        }
    )
