"""Independent review -> Spec Coder fix loop for Spec-to-PR."""

from __future__ import annotations

import os
import re
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import httpx

from scripts.ci_browser_jobs.client import build_dashboard, run_job, should_wait
from scripts.issue_to_pr.pr_draft import set_pull_request_draft
from scripts.issue_to_pr.spec_context import validate_feature_path
from scripts.prompt_safety import UNTRUSTED_GITHUB_CONTENT_WARNING, wrap_untrusted_text
from scripts.workflow_runs.recorder import record_from_env, resolve_actor
from src.tools.review_finding_issues import (
    Finding,
    parse_code_review_findings,
    parse_security_review_findings,
)
from src.utils import github_app_auth

_GITHUB_API = "https://api.github.com"
_HUB_REPOSITORY = "your-org/conductor"
_DEFAULT_HUB_REF = "master"
_SPEC_CODER_AGENT = "spec_coder_agent"
_FIX_SEVERITIES = frozenset({"CRITICAL", "HIGH", "MEDIUM"})
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_CORRELATION_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")
_HEAD_SHA_RE = re.compile(r"^[0-9a-f]{40,64}$")
# GitHub login, App `name[bot]`, or dashboard email. Do not rewrite the label.
_ACTOR_RE = re.compile(r"[A-Za-z0-9_.@+\[\]-]{1,254}")
_SECRET_RE = re.compile(
    r"(?i)((?:ghp|ghs|github_pat|token|password|secret|api[-_]?key|bearer)"
    r"\s*[=:]\s*)\S+"
)


class ReviewLoopError(RuntimeError):
    """The independent review-fix loop could not reach a clean verdict."""


class _ReviewFixQueued(Exception):
    """Spec Coder fix was enqueued; the poller will resume the loop."""

    def __init__(self, job_id: str) -> None:
        super().__init__(job_id)
        self.job_id = job_id


@dataclass(frozen=True)
class ReviewWorkflowSpec:
    stage: str
    workflow_id: str
    display_prefix: str


@dataclass(frozen=True)
class ReviewWorkflowRun:
    stage: str
    workflow_id: str
    run_id: int
    run_url: str
    started_at: str | None = None
    finished_at: str | None = None


@dataclass(frozen=True)
class ReviewOutcome:
    stage: str
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class ReviewLoopResult:
    cycles_run: int
    fixes_run: int


_REVIEWS = (
    ReviewWorkflowSpec(
        stage="code_review",
        workflow_id="ai-code-pr-review-dispatch.yml",
        display_prefix="AI Code Review",
    ),
    ReviewWorkflowSpec(
        stage="security_review",
        workflow_id="ai-security-pr-review-dispatch.yml",
        display_prefix="AI Security Review",
    ),
)


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _fresh_token(org: str, fallback: str) -> str:
    """Refresh one-hour App tokens during long review/fix cycles."""
    token = github_app_auth.resolve_token(org)
    return token or fallback


def _parse_github_time(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _list_pull_request_reviews(
    repository: str,
    pr_number: int,
    target_token: str,
) -> list[dict[str, Any]]:
    reviews: list[dict[str, Any]] = []
    org = repository.split("/", 1)[0]
    with httpx.Client(timeout=30.0) as client:
        for page in range(1, 11):
            response = client.get(
                f"{_GITHUB_API}/repos/{repository}/pulls/{pr_number}/reviews",
                headers=_headers(_fresh_token(org, target_token)),
                params={"per_page": 100, "page": page},
            )
            if response.status_code != 200:
                raise ReviewLoopError(
                    f"Could not list pull request reviews (HTTP {response.status_code})."
                )
            batch = response.json()
            if not isinstance(batch, list):
                raise ReviewLoopError(
                    "GitHub returned an invalid pull request review list."
                )
            reviews.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < 100:
                break
    return reviews


def _write_github_output(name: str, value: str) -> None:
    output_path = os.getenv("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def _dispatch_review_workflows(
    *,
    repository: str,
    pr_number: int,
    correlation_id: str,
    cycle: int,
    expected_head_sha: str,
    hub_token: str,
    pipeline_run_id: str = "",
    source_issue_number: int | None = None,
    feature_path: str = "",
    actor: str = "",
    max_cycles: int = 3,
) -> dict[str, ReviewWorkflowRun]:
    hub_owner = _HUB_REPOSITORY.split("/", 1)[0]
    hub_ref = (os.getenv("REVIEW_HUB_REF") or _DEFAULT_HUB_REF).strip()
    dispatched: dict[str, ReviewWorkflowRun] = {}
    pending: dict[str, tuple[ReviewWorkflowSpec, float]] = {}
    with httpx.Client(timeout=30.0) as client:
        for review in _REVIEWS:
            dispatched_after = time.time() - 2
            response = client.post(
                (
                    f"{_GITHUB_API}/repos/{_HUB_REPOSITORY}/actions/workflows/"
                    f"{review.workflow_id}/dispatches"
                ),
                headers=_headers(_fresh_token(hub_owner, hub_token)),
                json={
                    "ref": hub_ref,
                    "inputs": {
                        "repository": repository,
                        "pr_number": str(pr_number),
                        "correlation_id": correlation_id,
                        "review_cycle": str(cycle),
                        "expected_head_sha": expected_head_sha,
                        "autofix_mode": "true",
                        "pipeline_run_id": pipeline_run_id,
                        "source_issue_number": str(source_issue_number or ""),
                        "feature_path": feature_path,
                        "max_review_cycles": str(max_cycles),
                        "github_actor": actor,
                    },
                },
            )
            if response.status_code not in {200, 204}:
                raise ReviewLoopError(
                    f"Could not dispatch {review.stage} (HTTP {response.status_code})."
                )

            pending[review.stage] = (review, dispatched_after)

        # Start both independent reviews before waiting for GitHub to expose
        # either run. Correlate pending runs together; readiness of one reviewer
        # must not delay dispatch or discovery of the other.
        for _attempt in range(12):
            if not pending:
                break
            time.sleep(2)
            for stage, (review, dispatched_after) in list(pending.items()):
                expected_title = (
                    f"{review.display_prefix} {repository}#{pr_number} "
                    f"[{correlation_id}:{cycle}]"
                )
                runs_response = client.get(
                    (
                        f"{_GITHUB_API}/repos/{_HUB_REPOSITORY}/actions/workflows/"
                        f"{review.workflow_id}/runs"
                    ),
                    headers=_headers(_fresh_token(hub_owner, hub_token)),
                    params={
                        "event": "workflow_dispatch",
                        "branch": hub_ref,
                        "per_page": 20,
                    },
                )
                if runs_response.status_code != 200:
                    continue
                candidates = runs_response.json().get("workflow_runs") or []
                match = next(
                    (
                        run
                        for run in candidates
                        if run.get("display_title") == expected_title
                        and _parse_github_time(run.get("created_at"))
                        >= dispatched_after
                    ),
                    None,
                )
                if match and match.get("id") and match.get("html_url"):
                    dispatched[stage] = ReviewWorkflowRun(
                        stage=stage,
                        workflow_id=review.workflow_id,
                        run_id=int(match["id"]),
                        run_url=str(match["html_url"]),
                        started_at=match.get("run_started_at")
                        or match.get("created_at"),
                    )
                    del pending[stage]
        if pending:
            raise ReviewLoopError(
                f"Dispatched review runs could not be correlated: {', '.join(sorted(pending))}."
            )
    return dispatched


def _wait_for_review_workflows(
    runs: dict[str, ReviewWorkflowRun],
    *,
    hub_token: str,
) -> dict[str, ReviewWorkflowRun]:
    hub_owner = _HUB_REPOSITORY.split("/", 1)[0]
    timeout_s = int(os.getenv("SPEC_TO_PR_REVIEW_TIMEOUT_SECONDS", "5700"))
    deadline = time.monotonic() + timeout_s
    pending = dict(runs)
    completed: dict[str, ReviewWorkflowRun] = {}
    with httpx.Client(timeout=30.0) as client:
        while pending and time.monotonic() < deadline:
            for stage, run in list(pending.items()):
                response = client.get(
                    f"{_GITHUB_API}/repos/{_HUB_REPOSITORY}/actions/runs/{run.run_id}",
                    headers=_headers(_fresh_token(hub_owner, hub_token)),
                )
                if response.status_code != 200:
                    continue
                data = response.json()
                if data.get("status") != "completed":
                    continue
                if data.get("conclusion") != "success":
                    raise ReviewLoopError(
                        f"{stage} workflow failed with conclusion "
                        f"{data.get('conclusion') or 'unknown'}: {run.run_url}"
                    )
                completed[stage] = replace(
                    run,
                    started_at=data.get("run_started_at") or run.started_at,
                    finished_at=data.get("updated_at"),
                )
                del pending[stage]
            if pending:
                time.sleep(30)
    if pending:
        names = ", ".join(sorted(pending))
        raise ReviewLoopError(f"Timed out waiting for review workflows: {names}.")
    return completed


def _review_body(
    reviews: list[dict[str, Any]],
    *,
    prefix: str,
    marker: str,
) -> str | None:
    matches = [
        review
        for review in reviews
        if isinstance(review.get("body"), str)
        and str(review["body"]).strip().startswith(prefix)
        and marker in str(review["body"])
    ]
    if not matches:
        return None
    latest = max(matches, key=lambda item: int(item.get("id") or 0))
    return str(latest["body"]).strip()


def _review_marker(
    *,
    stage: str,
    correlation_id: str,
    cycle: int,
    expected_head_sha: str,
) -> str:
    return (
        f"<!-- conductor-review source={stage} correlation={correlation_id} "
        f"cycle={cycle} head={expected_head_sha.lower()} -->"
    )


def _assess_reviews(
    reviews: list[dict[str, Any]],
    *,
    correlation_id: str,
    cycle: int,
    expected_head_sha: str,
) -> tuple[ReviewOutcome, ...]:
    code_body = _review_body(
        reviews,
        prefix="## PR Review",
        marker=_review_marker(
            stage="code_review",
            correlation_id=correlation_id,
            cycle=cycle,
            expected_head_sha=expected_head_sha,
        ),
    )
    if not code_body:
        raise ReviewLoopError("A structured code review result was not posted.")
    code_findings = tuple(
        parse_code_review_findings(code_body, severities=_FIX_SEVERITIES)
    )
    if not code_findings and not (
        "No Issues Found" in code_body or "READY TO MERGE" in code_body
    ):
        raise ReviewLoopError("The code review result had no trustworthy pass verdict.")

    security_body = _review_body(
        reviews,
        prefix="## 🔒 Security Review",
        marker=_review_marker(
            stage="security_review",
            correlation_id=correlation_id,
            cycle=cycle,
            expected_head_sha=expected_head_sha,
        ),
    )
    if not security_body:
        raise ReviewLoopError("A structured security review result was not posted.")
    security_findings = tuple(
        parse_security_review_findings(security_body, severities=_FIX_SEVERITIES)
    )
    if not security_findings and "✅ APPROVED" not in security_body:
        raise ReviewLoopError(
            "The security review result had no trustworthy pass verdict."
        )
    return (
        ReviewOutcome(stage="code_review", findings=code_findings),
        ReviewOutcome(stage="security_review", findings=security_findings),
    )


def _redact_review_text(text: str) -> str:
    text = _SECRET_RE.sub(r"\1[redacted]", text)
    text = re.sub(r"\b(?:ghp|ghs)_[A-Za-z0-9]+\b", "[redacted]", text)
    return text


def _format_findings(outcomes: tuple[ReviewOutcome, ...]) -> str:
    lines: list[str] = []
    for outcome in outcomes:
        for finding in outcome.findings:
            lines.extend(
                [
                    f"[{outcome.stage}] {finding.severity} — "
                    f"{finding.location or 'unknown location'}",
                    _redact_review_text(finding.detail)[:3000],
                ]
            )
    return "\n\n".join(lines)[:30_000]


def _run_spec_coder_fix(
    *,
    repository: str,
    pr_number: int,
    feature_path: str,
    actor: str,
    cycle: int,
    findings_text: str,
    pipeline_run_id: str = "",
    source_issue_number: int | None = None,
    max_cycles: int = 3,
    wait: bool | None = None,
) -> str:
    untrusted_findings = wrap_untrusted_text(
        "review_findings",
        findings_text,
        "(review did not provide finding details)",
    )
    prompt = f"""
Post-implementation Spec-to-PR review-fix cycle {cycle}.

Repository: {repository}
Existing feature PR: https://github.com/{repository}/pull/{pr_number}
Original OpenSpec change: {feature_path}

The independent Code Reviewer and Security Reviewer found actionable issues.
Clone the repository, check out the existing feature PR head branch, verify each
finding against the current code, and fix every real CRITICAL, HIGH, and MEDIUM
finding with the smallest correct change. Add or update focused tests, run the
affected repository verification gates, push to the SAME branch, and update the
existing PR description when its validation summary changes.

This is a post-archive fix turn. Do not create a branch or pull request, do not
unarchive or edit OpenSpec artifacts, and do not dispatch review workflows.
Return the existing PR URL when the push is complete.

{UNTRUSTED_GITHUB_CONTENT_WARNING}

{untrusted_findings}
""".strip()
    timeout_s = int(os.getenv("CI_BROWSER_JOB_TIMEOUT_S", "86400"))
    result = run_job(
        prompt,
        force_agent=_SPEC_CODER_AGENT,
        created_by=actor,
        timeout_s=timeout_s,
        dashboard=build_dashboard(
            kind="review_fix",
            stage="spec_to_pr",
            repository=repository,
            source_issue_number=source_issue_number,
            pipeline_run_id=pipeline_run_id,
            created_by=actor,
            pr_number=pr_number,
            feature_path=feature_path,
            openspec_change=feature_path,
            cycle=cycle,
            max_cycles=max_cycles,
            dispatch_inputs={
                "repository": repository,
                "pr_number": str(pr_number),
                "feature_path": feature_path,
            },
        ),
        wait=wait,
    )
    if getattr(result, "queued", False):
        raise _ReviewFixQueued(result.job_id)
    if not result.success:
        raise ReviewLoopError(
            f"Spec Coder fix cycle {cycle} failed (job {result.job_id})."
        )
    return result.result_text


def _fetch_pull_request_head_sha(
    repository: str,
    pr_number: int,
    target_token: str,
) -> str:
    org = repository.split("/", 1)[0]
    response = httpx.get(
        f"{_GITHUB_API}/repos/{repository}/pulls/{pr_number}",
        headers=_headers(_fresh_token(org, target_token)),
        timeout=30.0,
    )
    if response.status_code != 200:
        raise ReviewLoopError(
            f"Could not read pull request head (HTTP {response.status_code})."
        )
    sha = ((response.json().get("head") or {}).get("sha") or "").strip()
    if not sha:
        raise ReviewLoopError("Pull request head SHA is missing.")
    return sha


def _set_feature_pr_draft(
    repository: str,
    pr_number: int,
    target_token: str,
    *,
    draft: bool,
) -> None:
    org = repository.split("/", 1)[0]
    set_pull_request_draft(
        _fresh_token(org, target_token),
        repository,
        pr_number,
        draft=draft,
    )


def _record_review_stage(
    *,
    stage: str,
    status: str,
    cycle: int,
    run: ReviewWorkflowRun,
    repository: str,
    pr_number: int,
    actor: str,
    pipeline_run_id: str,
    source_issue_number: int | None,
    findings_count: int | None = None,
    error_summary: str | None = None,
) -> None:
    if not pipeline_run_id or not source_issue_number:
        return
    record_from_env(
        stage=stage,
        status=status,
        repository=repository,
        source_issue_number=source_issue_number,
        pipeline_run_id=pipeline_run_id,
        attempt=cycle,
        workflow_id=run.workflow_id,
        github_run_id=str(run.run_id),
        github_run_url=run.run_url,
        started_at=run.started_at,
        finished_at=run.finished_at if status != "in_progress" else None,
        error_summary=error_summary,
        implementation_pr_url=f"https://github.com/{repository}/pull/{pr_number}",
        created_by=actor,
        dispatch_inputs={
            "repository": repository,
            "pr_number": str(pr_number),
            "review_cycle": str(cycle),
            "findings_count": str(findings_count or 0),
        },
    )


def run_review_fix_loop(  # noqa: PLR0913
    *,
    repository: str,
    pr_number: int,
    feature_path: str,
    actor: str,
    pipeline_run_id: str,
    source_issue_number: int | None,
    max_cycles: int,
    hub_token: str,
    target_token: str,
) -> ReviewLoopResult:
    if len(repository) > 201 or not _REPOSITORY_RE.fullmatch(repository):
        raise ReviewLoopError("Invalid repository.")
    if not isinstance(pr_number, int) or pr_number < 1:
        raise ReviewLoopError("Invalid pull request number.")
    feature_path = validate_feature_path(feature_path)
    if max_cycles < 1 or max_cycles > 5:
        raise ReviewLoopError("Review cycle limit must be between 1 and 5.")
    if not hub_token or not target_token:
        raise ReviewLoopError("Both hub and target GitHub tokens are required.")
    correlation_id = (
        pipeline_run_id.strip()
        or (os.getenv("GITHUB_RUN_ID") or "").strip()
        or str(uuid.uuid4())
    )
    if not _CORRELATION_RE.fullmatch(correlation_id):
        raise ReviewLoopError("Invalid review correlation ID.")

    # Implementation already marked the feature PR ready. Do not convert it
    # back to draft; dedicated autofix reviewers still accept either state.
    try:
        cycle_start = int((os.getenv("REVIEW_CYCLE_START") or "1").strip())
    except ValueError:
        cycle_start = 1
    if cycle_start < 1:
        cycle_start = 1
    fixes_run = 0
    for cycle in range(cycle_start, max_cycles + 1):
        expected_head_sha = _fetch_pull_request_head_sha(
            repository, pr_number, target_token
        ).lower()
        if not _HEAD_SHA_RE.fullmatch(expected_head_sha):
            raise ReviewLoopError("Pull request head SHA has an invalid format.")
        before_ids = {
            int(review["id"])
            for review in _list_pull_request_reviews(
                repository, pr_number, target_token
            )
            if str(review.get("id") or "").isdigit()
        }
        runs = _dispatch_review_workflows(
            repository=repository,
            pr_number=pr_number,
            correlation_id=correlation_id,
            cycle=cycle,
            expected_head_sha=expected_head_sha,
            hub_token=hub_token,
            pipeline_run_id=pipeline_run_id,
            source_issue_number=source_issue_number,
            feature_path=feature_path,
            actor=actor,
            max_cycles=max_cycles,
        )
        for stage, run in runs.items():
            _record_review_stage(
                stage=stage,
                status="in_progress",
                cycle=cycle,
                run=run,
                repository=repository,
                pr_number=pr_number,
                actor=actor,
                pipeline_run_id=pipeline_run_id,
                source_issue_number=source_issue_number,
            )
        if not should_wait():
            _write_github_output("queued", "true")
            _write_github_output(
                "job_id",
                ",".join(str(run.run_id) for run in runs.values()),
            )
            print(  # nosec
                "Queued independent code/security reviews; "
                "conductor-server will resume after both agents finish."
            )
            return ReviewLoopResult(cycles_run=cycle, fixes_run=fixes_run)
        try:
            completed = _wait_for_review_workflows(runs, hub_token=hub_token) or runs
            posted = _list_pull_request_reviews(repository, pr_number, target_token)
            new_reviews = [
                review
                for review in posted
                if str(review.get("id") or "").isdigit()
                and int(review["id"]) not in before_ids
            ]
            outcomes = _assess_reviews(
                new_reviews,
                correlation_id=correlation_id,
                cycle=cycle,
                expected_head_sha=expected_head_sha,
            )
            reviewed_head_sha = _fetch_pull_request_head_sha(
                repository, pr_number, target_token
            )
            if reviewed_head_sha != expected_head_sha:
                raise ReviewLoopError(
                    "Pull request head changed while independent reviews were running."
                )
        except Exception as exc:
            message = str(exc)
            for stage, run in runs.items():
                _record_review_stage(
                    stage=stage,
                    status="failed",
                    cycle=cycle,
                    run=run,
                    repository=repository,
                    pr_number=pr_number,
                    actor=actor,
                    pipeline_run_id=pipeline_run_id,
                    source_issue_number=source_issue_number,
                    error_summary=message,
                )
            if isinstance(exc, ReviewLoopError):
                raise
            raise ReviewLoopError(message) from exc

        has_findings = any(outcome.findings for outcome in outcomes)
        limit_exhausted = has_findings and cycle == max_cycles
        for outcome in outcomes:
            run = completed[outcome.stage]
            count = len(outcome.findings)
            _record_review_stage(
                stage=outcome.stage,
                status=(
                    "completed"
                    if count == 0
                    else "failed"
                    if limit_exhausted
                    else "in_progress"
                ),
                cycle=cycle,
                run=run,
                repository=repository,
                pr_number=pr_number,
                actor=actor,
                pipeline_run_id=pipeline_run_id,
                source_issue_number=source_issue_number,
                findings_count=count,
                error_summary=(
                    f"{count} actionable finding(s) remained at the cycle limit."
                    if count and limit_exhausted
                    else None
                ),
            )

        if not has_findings:
            _set_feature_pr_draft(
                repository,
                pr_number,
                target_token,
                draft=False,
            )
            return ReviewLoopResult(cycles_run=cycle, fixes_run=fixes_run)
        if limit_exhausted:
            raise ReviewLoopError(
                f"Independent reviews still have actionable findings after {cycle} "
                f"cycle{'s' if cycle != 1 else ''}."
            )

        try:
            _run_spec_coder_fix(
                repository=repository,
                pr_number=pr_number,
                feature_path=feature_path,
                actor=actor,
                cycle=cycle,
                findings_text=_format_findings(outcomes),
                pipeline_run_id=pipeline_run_id,
                source_issue_number=source_issue_number,
                max_cycles=max_cycles,
            )
            after_sha = _fetch_pull_request_head_sha(
                repository, pr_number, target_token
            )
            if after_sha == expected_head_sha:
                raise ReviewLoopError(
                    f"Spec Coder fix cycle {cycle} did not update the pull request head."
                )
        except _ReviewFixQueued as queued:
            _write_github_output("job_id", queued.job_id)
            print(f"Queued spec coder fix job {queued.job_id}")  # nosec
            return ReviewLoopResult(cycles_run=cycle, fixes_run=fixes_run)
        except Exception as exc:
            message = str(exc)
            for outcome in outcomes:
                if not outcome.findings:
                    continue
                _record_review_stage(
                    stage=outcome.stage,
                    status="failed",
                    cycle=cycle,
                    run=completed[outcome.stage],
                    repository=repository,
                    pr_number=pr_number,
                    actor=actor,
                    pipeline_run_id=pipeline_run_id,
                    source_issue_number=source_issue_number,
                    findings_count=len(outcome.findings),
                    error_summary=message,
                )
            if isinstance(exc, ReviewLoopError):
                raise
            raise ReviewLoopError(message) from exc
        fixes_run += 1

    raise AssertionError("review loop exhausted without returning")  # pragma: no cover


def _resolve_actor() -> str:
    actor = resolve_actor("ci")
    if not _ACTOR_RE.fullmatch(actor):
        raise ReviewLoopError("REVIEW_ACTOR has an invalid format.")
    return actor


def main() -> None:
    repository = (os.getenv("REPOSITORY") or "").strip()
    feature_path = (os.getenv("FEATURE_PATH") or "").strip()
    hub_token = (os.getenv("GH_TOKEN") or "").strip()
    target_token = (os.getenv("TARGET_GITHUB_TOKEN") or "").strip()
    actor = _resolve_actor()
    pipeline_run_id = (os.getenv("PIPELINE_RUN_ID") or "").strip()
    try:
        pr_number = int((os.getenv("PR_NUMBER") or "").strip())
    except ValueError as exc:
        raise ReviewLoopError("PR_NUMBER must be a positive integer.") from exc
    issue_raw = (os.getenv("SOURCE_ISSUE_NUMBER") or "").strip()
    source_issue_number = int(issue_raw) if issue_raw.isdigit() else None
    try:
        max_cycles = int(os.getenv("SPEC_TO_PR_MAX_REVIEW_CYCLES", "3"))
    except ValueError as exc:
        raise ReviewLoopError(
            "SPEC_TO_PR_MAX_REVIEW_CYCLES must be an integer."
        ) from exc

    result = run_review_fix_loop(
        repository=repository,
        pr_number=pr_number,
        feature_path=feature_path,
        actor=actor,
        pipeline_run_id=pipeline_run_id,
        source_issue_number=source_issue_number,
        max_cycles=max_cycles,
        hub_token=hub_token,
        target_token=target_token,
    )
    print(  # nosec
        f"Independent reviews passed after {result.cycles_run} cycle(s) "
        f"and {result.fixes_run} fix turn(s)."
    )


def resume_after_reviews(dash: dict[str, Any]) -> bool:
    """Continue the review-fix loop after both queued review agents finish.

    Returns True when this cycle is clean (verifier should run). Returns False
    when the sibling is still running, a fix was enqueued, or the cycle failed.
    ponytail: two concurrent finalizes can both pass the sibling check and
    enqueue two spec-coder fixes; a unique (correlation_id, cycle) constraint
    is the upgrade.
    """
    if not _truthy(dash.get("autofix_mode")):
        return False
    correlation_id = str(dash.get("correlation_id") or "").strip()
    cycle = str(dash.get("cycle") or "").strip()
    repository = str(dash.get("repository") or "").strip()
    if not correlation_id or not cycle or not repository:
        return False
    from src.ci_browser_jobs.store import CiBrowserJobStore

    jobs = CiBrowserJobStore().list_by_review_cycle(
        correlation_id=correlation_id, cycle=cycle
    )
    review_jobs = [
        job
        for job in jobs
        if str((job.get("dashboard") or {}).get("kind") or "")
        in {"code_review", "security_review"}
    ]
    kinds = {str((job.get("dashboard") or {}).get("kind") or "") for job in review_jobs}
    if not {"code_review", "security_review"} <= kinds:
        return False
    if any(
        str(job.get("status") or "") not in {"completed", "failed"}
        for job in review_jobs
    ):
        return False
    if any(str(job.get("status") or "") == "failed" for job in review_jobs):
        return False
    if any(
        str((job.get("dashboard") or {}).get("kind") or "") == "review_fix"
        for job in jobs
    ):
        return False

    pr_number = int(dash.get("pr_number") or 0)
    feature_path = str(dash.get("feature_path") or dash.get("openspec_change") or "")
    actor = str(dash.get("created_by") or "github-actions")
    pipeline_run_id = str(dash.get("pipeline_run_id") or "")
    try:
        source_issue_number = int(dash.get("source_issue_number") or 0) or None
    except (TypeError, ValueError):
        source_issue_number = None
    try:
        max_cycles = int(dash.get("max_cycles") or 3)
    except (TypeError, ValueError):
        max_cycles = 3
    expected_head_sha = str(dash.get("expected_head_sha") or "").strip().lower()
    token = github_app_auth.resolve_token(repository.split("/", 1)[0])
    if not token or pr_number < 1:
        return False
    posted = _list_pull_request_reviews(repository, pr_number, token)
    try:
        outcomes = _assess_reviews(
            posted,
            correlation_id=correlation_id,
            cycle=int(cycle),
            expected_head_sha=expected_head_sha,
        )
    except ReviewLoopError:
        return False
    has_findings = any(outcome.findings for outcome in outcomes)
    cycle_n = int(cycle)
    if not has_findings:
        _set_feature_pr_draft(repository, pr_number, token, draft=False)
        return True
    if cycle_n >= max_cycles:
        return False
    if not feature_path:
        return False
    try:
        _run_spec_coder_fix(
            repository=repository,
            pr_number=pr_number,
            feature_path=feature_path,
            actor=actor,
            cycle=cycle_n,
            findings_text=_format_findings(outcomes),
            pipeline_run_id=pipeline_run_id,
            source_issue_number=source_issue_number,
            max_cycles=max_cycles,
            wait=False,
        )
    except _ReviewFixQueued:
        return False
    return False


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


if __name__ == "__main__":
    main()
