"""Submit-and-poll client for the ci_browser_jobs Supabase queue.

Used by GitHub Actions dispatch scripts whose agent needs browser_tool (see
module docstring in ``scripts/ci_browser_jobs/__init__.py``). Uses the same
``CORE_AUTOMATION_SUPABASE_URL``/``CORE_AUTOMATION_SUPABASE_API_KEY`` those
scripts already carry as env vars — no new secrets.

On GitHub Actions the default is fire-and-forget: insert the row and exit so
the runner is not billed while conductor-server runs the agent. Set
``CI_BROWSER_WAIT=true`` to poll (tests / local). ``dashboard`` JSON on the
row is how the poller updates Builder pages from agent status, not the
workflow run.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from src.logging import get_logger
from src.supabase.client import create_patched_client
from supabase import Client

logger = get_logger(__name__)

TABLE = "ci_browser_jobs"
_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
# Matches ci_browser_jobs_poll_status default and the worker heartbeat cadence
# (15s). Pending unclaimed fail within this window. Running jobs that go stale
# with a persisted session become interrupted (not failed) so a new replica
# can resume; interrupted is not terminal.
STALE_AFTER_SECONDS = 60
_DASHBOARD_MAX_BYTES = 16_384
_DASHBOARD_KEY_RE = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")


class CiBrowserJobError(RuntimeError):
    """Raised when a job can't be submitted, or times out waiting for completion."""


@dataclass(frozen=True)
class CiBrowserJobResult:
    job_id: str
    status: str
    result_text: str

    @property
    def success(self) -> bool:
        return self.status == "completed"

    @property
    def queued(self) -> bool:
        """True when the job was inserted and this process is not waiting."""
        return self.status == "pending"


def should_wait() -> bool:
    """Whether this process should occupy a runner until the agent finishes.

    GitHub Actions must not: runner minutes are billed during sleep. Tests and
    local scripts still poll unless ``CI_BROWSER_WAIT`` overrides.
    """
    raw = os.getenv("CI_BROWSER_WAIT")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return os.getenv("GITHUB_ACTIONS") != "true"


def github_run_context() -> dict[str, str]:
    """Identify the short submit workflow run that enqueued this job."""
    server = (os.getenv("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
    repo = (os.getenv("GITHUB_REPOSITORY") or "").strip()
    run_id = (os.getenv("GITHUB_RUN_ID") or "").strip()
    out: dict[str, str] = {}
    if run_id:
        out["github_run_id"] = run_id
    if repo and run_id:
        out["github_run_url"] = f"{server}/{repo}/actions/runs/{run_id}"
    workflow = (
        os.getenv("GITHUB_WORKFLOW_REF") or os.getenv("GITHUB_WORKFLOW") or ""
    ).strip()
    if workflow:
        out["workflow_id"] = workflow
    return out


def _sanitize_dashboard(raw: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not raw:
        return None
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not _DASHBOARD_KEY_RE.fullmatch(key):
            continue
        if isinstance(value, str | int | bool):
            text = str(value).strip() if not isinstance(value, bool) else value
            if isinstance(text, str) and (not text or len(text) > 500):
                continue
            out[key] = value if isinstance(value, bool | int) else text
        elif isinstance(value, dict):
            nested = _sanitize_dashboard(value)
            if nested:
                out[key] = nested
        if len(out) >= 40:
            break
    encoded = json.dumps(out, default=str)
    if len(encoded.encode("utf-8")) > _DASHBOARD_MAX_BYTES:
        raise CiBrowserJobError("dashboard payload is too large.")
    return out or None


def build_dashboard(
    *,
    kind: str,
    stage: str,
    repository: str,
    source_issue_number: int | None = None,
    pipeline_run_id: str = "",
    created_by: str = "",
    **extra: Any,
) -> dict[str, Any]:
    """Context the poller needs to update Builder pages and GitHub checks."""
    payload: dict[str, Any] = {
        "kind": kind,
        "stage": stage,
        "repository": repository,
        **github_run_context(),
    }
    if source_issue_number is not None:
        payload["source_issue_number"] = source_issue_number
    if pipeline_run_id:
        payload["pipeline_run_id"] = pipeline_run_id
    if created_by:
        payload["created_by"] = created_by
    for key, value in extra.items():
        if value is None or value == "":
            continue
        payload[key] = value
    return payload


def _get_client() -> Client:
    url = os.getenv("CORE_AUTOMATION_SUPABASE_URL")
    key = os.getenv("CORE_AUTOMATION_SUPABASE_API_KEY")
    if not url or not key:
        raise CiBrowserJobError(
            "CORE_AUTOMATION_SUPABASE_URL and CORE_AUTOMATION_SUPABASE_API_KEY must be set."
        )
    return create_patched_client(url, key)


def submit_job(
    prompt: str,
    *,
    force_agent: str,
    created_by: str | None = None,
    dashboard: Mapping[str, Any] | None = None,
) -> str:
    """Insert a pending job row and return its id."""
    client = _get_client()
    row: dict[str, Any] = {
        "force_agent": force_agent,
        "prompt": prompt,
        "created_by": created_by,
    }
    sanitized = _sanitize_dashboard(dashboard)
    if sanitized:
        row["dashboard"] = sanitized
    response = client.table(TABLE).insert(row).execute()
    if not response.data:
        raise CiBrowserJobError("Failed to submit CI browser job: no row returned.")
    job_id = response.data[0]["id"]
    logger.info("ci_browser_job_submitted", job_id=job_id, force_agent=force_agent)
    return job_id


def _poll_status_row(
    client: Client,
    job_id: str,
    *,
    stale_after_seconds: int,
) -> dict | None:
    """Atomically read (and maybe fail-stale) one job via the SQL RPC."""
    response = client.rpc(
        "ci_browser_jobs_poll_status",
        {
            "p_job_id": job_id,
            "p_stale_after_seconds": stale_after_seconds,
        },
    ).execute()
    row = response.data
    if not row:
        return None
    # postgrest may return a bare object or a one-element list depending on
    # how the composite ROWTYPE is encoded.
    if isinstance(row, list):
        if not row:
            return None
        return row[0]
    return row


def poll_job(
    job_id: str,
    *,
    timeout_s: int = 3600,
    poll_interval_s: int = 10,
    stale_after_seconds: int = STALE_AFTER_SECONDS,
    stop_when: Callable[[], bool] | None = None,
) -> CiBrowserJobResult:
    """Poll until *job_id* reaches a terminal status, or raise on timeout.

    Uses ``ci_browser_jobs_poll_status`` so a pending job never claimed
    becomes ``failed`` within ``stale_after_seconds`` instead of hanging
    until *timeout_s*. A running job whose worker stopped heartbeating is
    released as ``interrupted`` when it has a session (deploy/crash resume)
    and only fails when there is no session to continue.

    ``stop_when`` is an out-of-band completion signal (Spec-to-PR watches the
    feature PR for archive). The agent process can keep running after the git
    work landed; waiting for that process is what times out the workflow.
    """
    client = _get_client()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        row = _poll_status_row(client, job_id, stale_after_seconds=stale_after_seconds)
        if row is None:
            raise CiBrowserJobError(f"CI browser job {job_id} not found.")
        status = row.get("status")
        if status == "interrupted":
            logger.info("ci_browser_job_waiting_for_resume", job_id=job_id)
        if status in _TERMINAL_STATUSES:
            return CiBrowserJobResult(
                job_id=job_id,
                status=status,
                result_text=row.get("result_text") or "",
            )
        if stop_when is not None and stop_when():
            return CiBrowserJobResult(
                job_id=job_id,
                status="completed",
                result_text=row.get("result_text") or "",
            )
        time.sleep(poll_interval_s)
    if stop_when is not None and stop_when():
        return CiBrowserJobResult(job_id=job_id, status="completed", result_text="")
    raise CiBrowserJobError(
        f"Timed out after {timeout_s}s waiting for CI browser job {job_id} to complete."
    )


def run_job(
    prompt: str,
    *,
    force_agent: str,
    created_by: str | None = None,
    timeout_s: int = 3600,
    poll_interval_s: int = 10,
    stale_after_seconds: int = STALE_AFTER_SECONDS,
    stop_when: Callable[[], bool] | None = None,
    dashboard: Mapping[str, Any] | None = None,
    wait: bool | None = None,
) -> CiBrowserJobResult:
    """Submit a job. Poll until complete only when *wait* is true.

    ``wait`` defaults to :func:`should_wait` (false on GitHub Actions).
    """
    job_id = submit_job(
        prompt,
        force_agent=force_agent,
        created_by=created_by,
        dashboard=dashboard,
    )
    # Write as soon as the row exists so a GHA cancel-during-wait does not
    # treat this as "stopped before enqueue" (verify mode polls for hours).
    output_path = os.getenv("GITHUB_OUTPUT")
    if output_path and job_id:
        with open(output_path, "a", encoding="utf-8") as handle:
            handle.write(f"job_id={job_id}\n")
    if wait is None:
        wait = should_wait()
    if not wait:
        logger.info("ci_browser_job_enqueued", job_id=job_id, force_agent=force_agent)
        return CiBrowserJobResult(job_id=job_id, status="pending", result_text="")
    return poll_job(
        job_id,
        timeout_s=timeout_s,
        poll_interval_s=poll_interval_s,
        stale_after_seconds=stale_after_seconds,
        stop_when=stop_when,
    )
