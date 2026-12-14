"""Finish GitHub/dashboard side effects after a ci_browser_jobs agent turn.

The submit workflow has already exited. This runs inside conductor-server.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from src.ci_browser_jobs.lifecycle import job_dashboard, sync_builder
from src.config.settings import settings
from src.logging import get_logger
from src.utils import github_app_auth

logger = get_logger(__name__)

_GITHUB_API = "https://api.github.com"
_HUB_REPOSITORY = ""  # Set to your Conductor repo, e.g. "my-org/conductor"
_HUB_REF = "master"
_HUB_OWNER = ""  # Set to your GitHub org
_IMPL_PR_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/(\d+)"
)
_MAX_VERIFIER_FIX_REPORT = 30_000


def finalize_job(
    job: dict[str, Any],
    *,
    agent_status: str,
    result_text: str = "",
) -> None:
    """Sync Builder, close a Check Run, and chain the next hub workflow."""
    sync_builder(job, agent_status=agent_status, result_text=result_text)
    dash = job_dashboard(job)
    if not dash:
        return
    if agent_status in {"completed", "failed", "cancelled"}:
        _complete_check_run(dash, agent_status=agent_status, result_text=result_text)
    kind = str(dash.get("kind") or dash.get("stage") or "")
    try:
        if kind == "issue_to_spec" and agent_status in {"completed", "failed"}:
            _finalize_issue_to_spec(dash, agent_status, result_text)
        elif kind == "spec_to_pr" and agent_status in {"completed", "failed"}:
            _finalize_spec_to_pr(dash, agent_status, result_text)
        elif kind in {"quality_check", "verifier"} and agent_status in {
            "completed",
            "failed",
        }:
            _finalize_quality_check(dash, agent_status, result_text)
        elif kind == "issue_to_pr" and agent_status in {"completed", "failed"}:
            _finalize_issue_to_pr(dash, agent_status, result_text)
        elif kind in {"code_review", "security_review"} and agent_status in {
            "completed",
            "failed",
        }:
            _finalize_review(kind, dash, agent_status, result_text)
        elif kind == "review_fix" and agent_status == "completed":
            _dispatch_spec_to_pr_review(dash, cycle_start=_next_cycle(dash))
        elif kind == "verifier_fix":
            return
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "ci_browser_job_finalize_failed",
            job_id=str(job.get("id") or ""),
            kind=kind,
            error_type=type(exc).__name__,
        )


def _next_cycle(dash: dict[str, Any]) -> int:
    try:
        return int(dash.get("cycle") or 1) + 1
    except (TypeError, ValueError):
        return 2


def _org(repository: str) -> str:
    return repository.split("/", 1)[0]


def _complete_check_run(
    dash: dict[str, Any],
    *,
    agent_status: str,
    result_text: str,
) -> None:
    check = dash.get("check_run")
    if not isinstance(check, dict):
        return
    try:
        check_id = int(check.get("id") or 0)
    except (TypeError, ValueError):
        check_id = 0
    owner = str(check.get("owner") or "")
    repo = str(check.get("repo") or "")
    if check_id < 1 or not owner or not repo:
        return
    token = github_app_auth.resolve_token(owner)
    if not token:
        logger.warning("ci_browser_job_check_run_skipped", reason="no_github_token")
        return
    if agent_status == "completed":
        conclusion = "success"
    elif agent_status == "cancelled":
        conclusion = "cancelled"
    else:
        conclusion = "failure"
    summary = (result_text or f"Agent {agent_status}.").strip()[:65000]
    response = httpx.patch(
        f"{_GITHUB_API}/repos/{owner}/{repo}/check-runs/{check_id}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={
            "status": "completed",
            "conclusion": conclusion,
            "output": {
                "title": (
                    "Spec-to-PR agent finished"
                    if conclusion == "success"
                    else "Spec-to-PR agent cancelled"
                    if conclusion == "cancelled"
                    else "Spec-to-PR agent failed"
                ),
                "summary": summary or "(no agent response)",
            },
        },
        timeout=30.0,
    )
    if response.status_code >= 300:
        logger.warning(
            "ci_browser_job_check_run_failed",
            status_code=response.status_code,
        )


def _dispatch_hub(workflow_id: str, inputs: dict[str, str]) -> None:
    token = github_app_auth.resolve_token(_HUB_OWNER)
    if not token:
        logger.warning("ci_browser_job_hub_dispatch_skipped", reason="no_github_token")
        return
    cleaned = {key: value for key, value in inputs.items() if value}
    response = httpx.post(
        (
            f"{_GITHUB_API}/repos/{_HUB_REPOSITORY}/actions/workflows/"
            f"{workflow_id}/dispatches"
        ),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={"ref": _HUB_REF, "inputs": cleaned},
        timeout=30.0,
    )
    if response.status_code not in {200, 204}:
        logger.warning(
            "ci_browser_job_hub_dispatch_failed",
            workflow_id=workflow_id,
            status_code=response.status_code,
        )


def _dispatch_spec_to_pr_review(dash: dict[str, Any], *, cycle_start: int) -> None:
    _dispatch_hub(
        "ai-spec-to-pr-dispatch.yml",
        {
            "phase": "review",
            "repository": str(dash.get("repository") or ""),
            "pr_number": str(dash.get("pr_number") or ""),
            "feature_path": str(
                dash.get("openspec_change") or dash.get("feature_path") or ""
            ),
            "github_actor": str(dash.get("created_by") or ""),
            "pipeline_run_id": str(dash.get("pipeline_run_id") or ""),
            "linked_issue_number": str(dash.get("source_issue_number") or ""),
            "review_cycle_start": str(cycle_start),
        },
    )


def _finalize_issue_to_spec(
    dash: dict[str, Any],
    agent_status: str,
    result_text: str,
) -> None:
    from scripts.issue_to_pr.preflight import (
        IssueContext,
        open_pr_url_for_issue,
        refresh_installation_token,
    )
    from scripts.issue_to_pr.run_issue_to_spec_agent import (
        _ensure_spec_pr_draft,
        _record_spec_links,
        _record_stage,
    )

    repository = str(dash.get("repository") or "")
    try:
        issue_number = int(dash.get("source_issue_number") or 0)
    except (TypeError, ValueError):
        issue_number = 0
    if not repository or issue_number < 1:
        return
    token = github_app_auth.resolve_token(_org(repository))
    if not token:
        return
    token = refresh_installation_token(repository, token)
    issue = IssueContext(
        repository=repository,
        number=issue_number,
        title="",
        body="",
        html_url=f"https://github.com/{repository}/issues/{issue_number}",
        state="open",
        labels=[],
        default_branch="",
    )
    pipeline_run_id = str(dash.get("pipeline_run_id") or "")
    actor = str(dash.get("created_by") or "github-actions")
    if agent_status == "failed":
        _record_stage(
            status="failed",
            issue=issue,
            pipeline_run_id=pipeline_run_id,
            actor=actor,
            error_summary=result_text or "Agent failed",
        )
        return
    pr_url = open_pr_url_for_issue(token, repository, issue_number)
    if not pr_url:
        _record_stage(
            status="skipped",
            issue=issue,
            pipeline_run_id=pipeline_run_id,
            actor=actor,
            error_summary=(
                result_text.strip()
                or "The agent completed without opening a spec pull request."
            ),
        )
        return
    links = _record_spec_links(token, issue, pr_url, pipeline_run_id=pipeline_run_id)
    _ensure_spec_pr_draft(token, pr_url)
    _record_stage(
        status="completed",
        issue=issue,
        pipeline_run_id=pipeline_run_id,
        actor=actor,
        spec_pr_url=pr_url,
        openspec_change=links.openspec_change or None,
        artifact_urls=[pr_url],
    )


def _finalize_spec_to_pr(
    dash: dict[str, Any],
    agent_status: str,
    result_text: str,
) -> None:
    from scripts.issue_to_pr.run_issue_to_pr_agent import finalize_queued_spec_to_pr

    ok = finalize_queued_spec_to_pr(
        repository=str(dash.get("repository") or ""),
        pr_number=int(dash.get("pr_number") or 0),
        feature_path=str(dash.get("openspec_change") or dash.get("feature_path") or ""),
        pipeline_run_id=str(dash.get("pipeline_run_id") or ""),
        actor=str(dash.get("created_by") or "github-actions"),
        agent_status=agent_status,
        result_text=result_text,
        source_issue_number=int(dash.get("source_issue_number") or 0) or None,
    )
    if ok:
        _dispatch_spec_to_pr_review(dash, cycle_start=1)


def _finalize_quality_check(
    dash: dict[str, Any],
    agent_status: str,
    result_text: str,
) -> None:
    from scripts.discovery.run_discovery_agent import (
        _extract_filed_issue_urls,
        _missing_verifier_verdicts,
    )
    from scripts.workflow_runs.recorder import (
        record_from_env,
        record_quality_check_outcome,
    )

    missing = (
        _missing_verifier_verdicts(result_text)
        if str(dash.get("kind") or dash.get("stage")) == "verifier"
        or str(dash.get("mode") or "") == "verify"
        else []
    )
    succeeded = agent_status == "completed" and not missing
    status = "completed" if succeeded else "failed"
    error_summary = None
    if not succeeded:
        error_summary = (
            f"Verifier response missing required trailers: {', '.join(missing)}"
            if missing
            else (result_text or "Quality check failed")
        )
    repository = str(dash.get("repository") or "")
    issue = dash.get("source_issue_number")
    exclude = set()
    if repository and issue:
        exclude.add(f"https://github.com/{repository}/issues/{issue}")
    artifacts = _extract_filed_issue_urls(result_text, exclude=exclude)
    inputs = dash.get("dispatch_inputs")
    dispatch_inputs = dict(inputs) if isinstance(inputs, dict) else {}
    if repository:
        dispatch_inputs["repository"] = repository
    is_verifier = (
        str(dash.get("kind") or "") == "verifier"
        or str(dash.get("stage") or "") == "verifier"
        or str(dash.get("mode") or "") == "verify"
    )
    spec, feature = _verifier_trailers(result_text) if is_verifier else ("", "")
    if spec:
        dispatch_inputs["spec_match"] = spec
    if feature:
        dispatch_inputs["feature_implemented"] = feature
    is_verifier_stage = (
        str(dash.get("kind") or "") == "verifier"
        or str(dash.get("stage") or "") == "verifier"
    )
    record_quality_check_outcome(
        status=status,
        pipeline_run_id=str(dash.get("pipeline_run_id") or "") or None,
        github_run_id=str(dash.get("github_run_id") or "") or None,
        error_summary=error_summary,
        artifact_urls=artifacts or None,
        dispatch_inputs=dispatch_inputs,
        created_by=str(dash.get("created_by") or "") or None,
        # A verifier's Slack alert goes out from the verifier stage row
        # (sync_builder's record_from_env); a plain quality check has no
        # other terminal record, so it alerts from here.
        notify=not is_verifier_stage,
    )
    if is_verifier_stage:
        try:
            issue_number = int(issue or 0)
        except (TypeError, ValueError):
            issue_number = 0
        if repository and issue_number > 0:
            record_from_env(
                stage="verifier",
                status=status,
                repository=repository,
                source_issue_number=issue_number,
                pipeline_run_id=str(dash.get("pipeline_run_id") or "") or None,
                error_summary=error_summary,
                artifact_urls=artifacts or None,
                spec_pr_url=str(dash.get("spec_pr_url") or "") or None,
                implementation_pr_url=str(dash.get("implementation_pr_url") or "")
                or None,
                openspec_change=str(dash.get("openspec_change") or "") or None,
                dispatch_inputs=dispatch_inputs,
            )
        _publish_queued_verifier(dash, result_text, spec=spec, feature=feature)


def _verifier_trailers(result_text: str) -> tuple[str, str]:
    from scripts.discovery.run_discovery_agent import (
        _FEATURE_IMPLEMENTED_RE,
        _SPEC_MATCH_RE,
    )

    spec_hits = list(_SPEC_MATCH_RE.finditer(result_text or ""))
    feature_hits = list(_FEATURE_IMPLEMENTED_RE.finditer(result_text or ""))
    spec = spec_hits[-1].group(1) if spec_hits else ""
    feature = feature_hits[-1].group(1) if feature_hits else ""
    return spec, feature


def _publish_queued_verifier(
    dash: dict[str, Any],
    result_text: str,
    *,
    spec: str,
    feature: str,
) -> None:
    """Post the verify COMMENT and enqueue a fix; the submit workflow already exited."""
    match = _IMPL_PR_RE.match(str(dash.get("implementation_pr_url") or ""))
    if spec and feature and match:
        try:
            _post_verifier_comment(
                owner=match.group(1),
                repo=match.group(2),
                pr_number=int(match.group(3)),
                spec=spec,
                feature=feature,
                report=result_text,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "ci_browser_job_verifier_review_failed",
                error_type=type(exc).__name__,
            )
    if spec == "MISMATCH" or feature == "NO":
        repository = str(dash.get("repository") or "")
        feature_path = str(dash.get("openspec_change") or "")
        if repository and feature_path and match:
            try:
                _dispatch_hub(
                    "verifier-fix-dispatch.yml",
                    {
                        "repository": repository,
                        "pr_number": str(int(match.group(3))),
                        "feature_path": feature_path,
                        "cycle": str(dash.get("cycle") or "1"),
                        "verifier_report": (result_text or "")[
                            :_MAX_VERIFIER_FIX_REPORT
                        ],
                        "github_actor": str(dash.get("created_by") or ""),
                        "pipeline_run_id": str(dash.get("pipeline_run_id") or ""),
                    },
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "ci_browser_job_verifier_fix_dispatch_failed",
                    error_type=type(exc).__name__,
                )


def _post_verifier_comment(
    *,
    owner: str,
    repo: str,
    pr_number: int,
    spec: str,
    feature: str,
    report: str,
) -> None:
    token = github_app_auth.resolve_token(owner)
    if not token:
        logger.warning(
            "ci_browser_job_verifier_review_skipped", reason="no_github_token"
        )
        return
    passed = spec == "COMPLETE" and feature in {"YES", "N/A"}
    headline = (
        "**Verifier** — the implementation matches the approved spec."
        if passed
        else "**Verifier** — requesting changes."
    )
    body = (
        f"{headline}\n\n"
        f"SPEC-MATCH: {spec}\n"
        f"FEATURE-IMPLEMENTED: {feature}\n\n"
        f"```\n{(report or '')[:20000]}\n```"
    )
    response = httpx.post(
        f"{_GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}/reviews",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={"event": "COMMENT", "body": body},
        timeout=30.0,
    )
    if response.status_code >= 300:
        logger.warning(
            "ci_browser_job_verifier_review_failed",
            status_code=response.status_code,
        )


def _int_dash(dash: dict[str, Any], key: str, default: int = 0) -> int:
    try:
        return int(dash.get(key) or default)
    except (TypeError, ValueError):
        return default


def _finalize_issue_to_pr(
    dash: dict[str, Any],
    agent_status: str,
    result_text: str,
) -> None:
    from scripts.issue_to_pr.run_issue_to_pr_agent import finalize_queued_issue_to_pr

    finalize_queued_issue_to_pr(
        repository=str(dash.get("repository") or ""),
        issue_number=_int_dash(dash, "source_issue_number"),
        actor=str(dash.get("created_by") or "github-actions"),
        agent_status=agent_status,
        result_text=result_text,
    )


def _review_marker(dash: dict[str, Any], source: str) -> str:
    correlation = str(dash.get("correlation_id") or "").strip()
    cycle = str(dash.get("cycle") or "").strip()
    sha = str(dash.get("expected_head_sha") or "").strip().lower()
    if not correlation:
        return ""
    return (
        f"<!-- conductor-review source={source} correlation={correlation} "
        f"cycle={cycle} head={sha} -->"
    )


def _finalize_review(
    kind: str,
    dash: dict[str, Any],
    agent_status: str,
    result_text: str,
) -> None:
    if kind == "code_review":
        from scripts.review.ai_code_pr_review import finalize_queued_code_review

        finalize_queued_code_review(
            repository=str(dash.get("repository") or ""),
            pr_number=_int_dash(dash, "pr_number"),
            agent_status=agent_status,
            result_text=result_text,
            marker=_review_marker(dash, "code_review"),
            pipeline_run_id=str(dash.get("pipeline_run_id") or ""),
            source_issue_number=_int_dash(dash, "source_issue_number") or None,
            created_by=str(dash.get("created_by") or "") or None,
            cycle=_int_dash(dash, "cycle", 1),
            autofix=_truthy(dash.get("autofix_mode")),
        )
    else:
        from scripts.security_review.ai_security_pr_review import (
            finalize_queued_security_review,
        )

        finalize_queued_security_review(
            repository=str(dash.get("repository") or ""),
            pr_number=_int_dash(dash, "pr_number"),
            agent_status=agent_status,
            result_text=result_text,
            marker=_review_marker(dash, "security_review"),
            pipeline_run_id=str(dash.get("pipeline_run_id") or ""),
            source_issue_number=_int_dash(dash, "source_issue_number") or None,
            created_by=str(dash.get("created_by") or "") or None,
            cycle=_int_dash(dash, "cycle", 1),
            autofix=_truthy(dash.get("autofix_mode")),
        )
    if _truthy(dash.get("autofix_mode")):
        from scripts.spec_to_pr.review_fix_loop import resume_after_reviews

        if resume_after_reviews(dash):
            _dispatch_verifier(dash)


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _dispatch_verifier(dash: dict[str, Any]) -> None:
    repository = str(dash.get("repository") or "")
    issue = str(dash.get("source_issue_number") or "")
    if not repository or not issue:
        return
    token = github_app_auth.resolve_token(_HUB_OWNER)
    if not token:
        logger.warning(
            "ci_browser_job_verifier_dispatch_skipped", reason="no_github_token"
        )
        return
    response = httpx.post(
        (
            f"{_GITHUB_API}/repos/{settings.QUALITY_AUTOMATION_REPO}/actions/workflows/"
            "verifier.yml/dispatches"
        ),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json={
            "ref": "main",
            "inputs": {
                "repository": repository,
                "issue_number": issue,
                "pipeline_run_id": str(dash.get("pipeline_run_id") or ""),
            },
        },
        timeout=30.0,
    )
    if response.status_code not in {200, 204}:
        logger.warning(
            "ci_browser_job_verifier_dispatch_failed",
            status_code=response.status_code,
        )
        return
    from scripts.workflow_runs.recorder import record_from_env

    record_from_env(
        stage="verifier",
        status="dispatched",
        repository=repository,
        source_issue_number=int(issue),
        pipeline_run_id=str(dash.get("pipeline_run_id") or "") or None,
        workflow_id="verifier.yml",
        created_by=str(dash.get("created_by") or "") or None,
        implementation_pr_url=(
            f"https://github.com/{repository}/pull/{dash.get('pr_number')}"
            if dash.get("pr_number")
            else None
        ),
    )
