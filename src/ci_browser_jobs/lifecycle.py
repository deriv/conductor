"""Map ci_browser_jobs agent status onto builder_workflow_runs.

GitHub Actions only enqueues the job. Builder pages must follow the agent
(pending → running → completed/failed), not the short submit workflow.
"""

from __future__ import annotations

from typing import Any

from scripts.workflow_runs.recorder import (
    STAGES,
    record_from_env,
    record_quality_check_outcome,
    stage_deliverable_exists,
)
from src.logging import get_logger

logger = get_logger(__name__)

JOB_STATUS_TO_BUILDER = {
    "pending": "dispatched",
    "running": "in_progress",
    "interrupted": "in_progress",
    "completed": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
}


def job_dashboard(job: dict[str, Any]) -> dict[str, Any]:
    raw = job.get("dashboard")
    return raw if isinstance(raw, dict) else {}


def job_is_superseded(job: dict[str, Any]) -> bool:
    """True when this issue already has the PR this job was going to produce."""
    dash = job_dashboard(job)
    stage = str(dash.get("stage") or "")
    if stage not in {"issue_to_spec", "spec_to_pr"}:
        return False
    repository = str(dash.get("repository") or "")
    try:
        issue_number = int(dash.get("source_issue_number"))
    except (TypeError, ValueError):
        return False
    if not repository or issue_number < 1:
        return False
    try:
        return stage_deliverable_exists(stage, repository, issue_number)
    except Exception:  # noqa: BLE001 — heartbeat must keep pinging
        return False


def sync_builder(
    job: dict[str, Any],
    *,
    agent_status: str,
    result_text: str = "",
) -> None:
    """Write agent status onto the matching builder stage. Never raises."""
    try:
        dash = job_dashboard(job)
        kind = str(dash.get("kind") or "")
        # Fix agents are not a Builder stage. Using stage=verifier would
        # overwrite the real verifier row while quality-automation re-checks.
        if kind == "verifier_fix":
            return
        stage = str(dash.get("stage") or "")
        builder_status = JOB_STATUS_TO_BUILDER.get(agent_status)
        if not stage or not builder_status:
            return
        if stage not in STAGES:
            return
        job_id = str(job.get("id") or "")
        dispatch_inputs = dash.get("dispatch_inputs")
        if not isinstance(dispatch_inputs, dict):
            dispatch_inputs = {}
        inputs = {
            str(key): str(value)
            for key, value in dispatch_inputs.items()
            if isinstance(key, str) and isinstance(value, str | int | bool)
        }
        # Nested dispatch_inputs is often a short snapshot. Copy identifiers
        # from the dashboard envelope so upsert merge still has them.
        repository = str(dash.get("repository") or "")
        if repository:
            inputs["repository"] = repository
        for key in ("pr_number", "feature_path", "openspec_change", "mode"):
            raw = dash.get(key)
            if raw is None or raw == "":
                continue
            inputs.setdefault(key, str(raw))
        issue = dash.get("source_issue_number")
        if issue is not None and str(issue).strip():
            inputs.setdefault("issue_number", str(issue))
        if job_id:
            inputs["ci_browser_job_id"] = job_id
        error_summary = (
            result_text if builder_status == "failed" and result_text else None
        )
        if stage == "quality_check":
            record_quality_check_outcome(
                status=builder_status,
                pipeline_run_id=str(dash.get("pipeline_run_id") or "") or None,
                github_run_id=str(dash.get("github_run_id") or "") or None,
                error_summary=error_summary,
                dispatch_inputs=inputs,
                created_by=str(dash.get("created_by") or "") or None,
                # Completed/failed are re-recorded with the authoritative
                # outcome by finalize's quality-check pass, which owns the
                # Slack alert for those; dispatched/in_progress/cancelled
                # alert here (the recorder dedupes repeated statuses).
                notify=builder_status not in {"completed", "failed"},
            )
            return
        if stage == "verifier":
            record_quality_check_outcome(
                status=builder_status,
                pipeline_run_id=str(dash.get("pipeline_run_id") or "") or None,
                github_run_id=str(dash.get("github_run_id") or "") or None,
                error_summary=error_summary,
                dispatch_inputs=inputs,
            )
        issue = dash.get("source_issue_number")
        try:
            issue_number = int(issue) if issue is not None else 0
        except (TypeError, ValueError):
            issue_number = 0
        if not repository or issue_number < 1:
            return
        record_from_env(
            stage=stage,
            status=builder_status,
            repository=repository,
            source_issue_number=issue_number,
            pipeline_run_id=str(dash.get("pipeline_run_id") or "") or None,
            created_by=str(dash.get("created_by") or "") or None,
            workflow_id=str(dash.get("workflow_id") or "") or None,
            github_run_id=str(dash.get("github_run_id") or "") or None,
            github_run_url=str(dash.get("github_run_url") or "") or None,
            openspec_change=str(dash.get("openspec_change") or "") or None,
            spec_pr_url=str(dash.get("spec_pr_url") or "") or None,
            implementation_pr_url=str(dash.get("implementation_pr_url") or "") or None,
            error_summary=error_summary,
            dispatch_inputs=inputs,
        )
    except Exception as exc:  # noqa: BLE001 — dashboard must not fail the agent
        logger.warning(
            "ci_browser_job_dashboard_sync_failed",
            job_id=str(job.get("id") or ""),
            error_type=type(exc).__name__,
        )
