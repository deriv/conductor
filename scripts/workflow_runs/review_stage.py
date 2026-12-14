"""Report a hub review run's outcome onto its builder pipeline stage row.

Shared by ``scripts/review/ai_code_pr_review.py`` and
``scripts/security_review/ai_security_pr_review.py``, which are otherwise
independent entry points that would each need this identical block.

Only dashboard-dispatched reviews carry ``PIPELINE_RUN_ID`` /
``SOURCE_ISSUE_NUMBER``. PR-event reviews leave both empty and record nothing:
there is no pipeline row to attach to, and ``build_lifecycle_event`` would
otherwise invent a ``pipeline_run_id`` that violates the table's foreign key.
"""

from __future__ import annotations

import os
import time

from scripts.workflow_runs.recorder import record_from_env, resolve_actor
from src.logging import get_logger

logger = get_logger(__name__)

# Each review script names its cycle env var after its own workflow.
_CYCLE_ENV = {
    "code_review": "CODE_REVIEW_CYCLE",
    "security_review": "SECURITY_REVIEW_CYCLE",
}
_TERMINAL_STATUSES = frozenset({"completed", "failed", "skipped", "cancelled"})


def _review_cycle(stage: str) -> int:
    raw = (os.getenv(_CYCLE_ENV[stage]) or "").strip()
    # Upsert takes max(newest existing attempt, this), so an absent/garbage
    # cycle still lands on the dashboard's own row rather than opening a second.
    return int(raw) if raw.isdigit() and int(raw) >= 1 else 1


def record_review_stage(
    *,
    stage: str,
    status: str,
    repository: str,
    pr_number: int,
    findings_count: int | None = None,
    error_summary: str | None = None,
    pipeline_run_id: str | None = None,
    source_issue_number: int | None = None,
    created_by: str | None = None,
    cycle: int | None = None,
    ci_browser_job_id: str | None = None,
) -> None:
    """Upsert this review's status onto its ``builder_workflow_runs`` row.

    Advisory: ``record_from_env`` swallows and logs its own failures, so
    monitoring can never fail a review that already ran.
    """
    if stage not in _CYCLE_ENV:
        raise ValueError(f"not a review stage: {stage}")
    pipeline_run_id = (pipeline_run_id or os.getenv("PIPELINE_RUN_ID") or "").strip()
    if source_issue_number is not None:
        issue_raw = str(source_issue_number)
    else:
        issue_raw = (os.getenv("SOURCE_ISSUE_NUMBER") or "").strip()
    if not pipeline_run_id or not issue_raw.isdigit():
        logger.debug(
            "review_stage_recorder_skipped",
            stage=stage,
            reason="no_pipeline_run_id_or_issue",
        )
        return

    cycle = cycle if cycle is not None else _review_cycle(stage)
    inputs = {
        "repository": repository,
        "pr_number": str(pr_number),
        "review_cycle": str(cycle),
        "findings_count": str(findings_count or 0),
    }
    if ci_browser_job_id:
        inputs["ci_browser_job_id"] = ci_browser_job_id
    record_from_env(
        stage=stage,
        status=status,
        repository=repository,
        source_issue_number=int(issue_raw),
        pipeline_run_id=pipeline_run_id,
        attempt=cycle,
        # started_at is deliberately omitted: the dashboard set it when it
        # dispatched, and the upsert only writes the keys it sends.
        finished_at=(
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            if status in _TERMINAL_STATUSES
            else None
        ),
        error_summary=error_summary,
        implementation_pr_url=f"https://github.com/{repository}/pull/{pr_number}",
        created_by=created_by or resolve_actor(),
        dispatch_inputs=inputs,
    )
