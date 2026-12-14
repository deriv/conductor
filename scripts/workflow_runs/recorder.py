"""Lifecycle-event recorder for builder pipeline monitoring.

Workflows call this advisory helper so dashboard monitoring cannot break the
production run. Failures are logged and swallowed by ``record_lifecycle_event``.

Persists directly to Supabase PostgREST with the service-role key
(``CORE_AUTOMATION_SUPABASE_URL`` + ``CORE_AUTOMATION_SUPABASE_API_KEY``).
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib import error, request
from urllib.parse import quote

from scripts.workflow_runs.slack_notify import (
    is_machine_actor,
    notify_workflow_finished,
)
from src.logging import get_logger

logger = get_logger(__name__)

STAGES = frozenset(
    {
        "issue_to_spec",
        "spec_to_pr",
        "code_review",
        "security_review",
        "verifier",
        "quality_check",
    }
)
STATUSES = frozenset(
    {
        "queued",
        "in_progress",
        "waiting_for_merge",
        "completed",
        "failed",
        "skipped",
        "cancelled",
        "unknown",
        "dispatched",
    }
)
# Statuses a cancelled run may still be sitting on. Mirrors ACTIVE_BUILDER_STATUSES
# in supabase/functions/sync-github-issue-state/index.ts.
_ACTIVE_STATUSES = ("queued", "in_progress", "waiting_for_merge", "dispatched")
_STAGE_ORDER = (
    "issue_to_spec",
    "spec_to_pr",
    "code_review",
    "security_review",
    "verifier",
    "quality_check",
)
_SECRET_KEY_RE = re.compile(r"secret|token|password|key|bypass|authorization", re.I)
_GITHUB_URL_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_.\-/\#]+$")
_RUN_URL_ID_RE = re.compile(r"/actions/runs/(\d+)")
_ACTIONS_RUN_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/actions/runs/(\d+)"
)
_CONVERSATION_SESSION_RE = re.compile(r"/conversations/([A-Za-z0-9._\-]+)")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SUPERSEDED_REASON = "Stopped: stage already completed"
_LIVE_JOB_STATUSES = ("pending", "running", "interrupted")
_DONE_STATUSES = frozenset({"completed", "skipped"})
# waiting_for_merge is a real wait, not leftover duplicate work.
_STOPPABLE_LEFTOVER_STATUSES = ("queued", "in_progress", "dispatched")
_CANCELABLE_HUB_REPOS = frozenset({"your-org/conductor", "your-org/quality-automation"})
_HUB_BY_STAGE = {
    "issue_to_spec": ("your-org", "conductor"),
    "spec_to_pr": ("your-org", "conductor"),
    "code_review": ("your-org", "conductor"),
    "security_review": ("your-org", "conductor"),
    "quality_check": ("your-org", "conductor"),
    "verifier": ("your-org", "quality-automation"),
}
_MAX_ERROR = 500
_MAX_ARTIFACTS = 20


@dataclass(frozen=True)
class LifecycleEvent:
    event_id: str
    pipeline_run_id: str
    stage: str
    status: str
    repository: str
    source_issue_number: int
    timestamp: str
    source_issue_url: str | None = None
    attempt: int = 1
    workflow_id: str | None = None
    github_run_id: str | None = None
    github_run_url: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    error_summary: str | None = None
    artifact_urls: list[str] = field(default_factory=list)
    dispatch_inputs: dict[str, str] = field(default_factory=dict)
    spec_pr_url: str | None = None
    implementation_pr_url: str | None = None
    openspec_change: str | None = None
    created_by: str | None = None

    def to_payload(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


def redact_error_summary(text: str | None, *, max_len: int = _MAX_ERROR) -> str | None:
    if not text:
        return None
    cleaned = re.sub(
        r"(?i)(token|secret|password|authorization)=\S+",
        r"\1=[redacted]",
        text,
    )
    cleaned = re.sub(r"ghp_[A-Za-z0-9]+", "[redacted]", cleaned)
    cleaned = re.sub(r"ghs_[A-Za-z0-9]+", "[redacted]", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1] + "…"
    return cleaned or None


def sanitize_dispatch_inputs(raw: Mapping[str, Any] | None) -> dict[str, str]:
    if not raw:
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z_][a-z0-9_]{0,63}", key):
            continue
        if _SECRET_KEY_RE.search(key):
            continue
        if not isinstance(value, str | int | bool):
            continue
        text = str(value).strip()
        if not text or len(text) > 500:
            continue
        out[key] = text
        if len(out) >= 30:
            break
    return out


def _merge_dispatch_inputs(
    existing: Any,
    incoming: Mapping[str, Any] | None,
) -> dict[str, str]:
    """Keep stored keys when agent sync sends a short snapshot."""
    prior = sanitize_dispatch_inputs(existing) if isinstance(existing, dict) else {}
    return {**prior, **sanitize_dispatch_inputs(incoming)}


def sanitize_artifact_urls(urls: list[str] | None) -> list[str]:
    if not urls:
        return []
    out: list[str] = []
    for url in urls:
        if isinstance(url, str) and _GITHUB_URL_RE.match(url.strip()):
            out.append(url.strip())
        if len(out) >= _MAX_ARTIFACTS:
            break
    return out


def build_lifecycle_event(
    *,
    stage: str,
    status: str,
    repository: str,
    source_issue_number: int,
    pipeline_run_id: str | None = None,
    event_id: str | None = None,
    attempt: int = 1,
    error_summary: str | None = None,
    artifact_urls: list[str] | None = None,
    dispatch_inputs: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> LifecycleEvent:
    if stage not in STAGES:
        raise ValueError(f"invalid stage: {stage}")
    if status not in STATUSES:
        raise ValueError(f"invalid status: {status}")
    if not _REPO_RE.match(repository):
        raise ValueError("invalid repository")
    if not isinstance(source_issue_number, int) or source_issue_number < 1:
        raise ValueError("invalid source_issue_number")
    if attempt < 1:
        raise ValueError("invalid attempt")

    run_id = pipeline_run_id or new_pipeline_run_id()
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return LifecycleEvent(
        event_id=event_id or str(uuid.uuid4()),
        pipeline_run_id=run_id,
        stage=stage,
        status=status,
        repository=repository,
        source_issue_number=source_issue_number,
        timestamp=now,
        attempt=attempt,
        error_summary=redact_error_summary(error_summary),
        artifact_urls=sanitize_artifact_urls(artifact_urls),
        dispatch_inputs=sanitize_dispatch_inputs(dispatch_inputs),
        source_issue_url=kwargs.get("source_issue_url"),
        workflow_id=kwargs.get("workflow_id"),
        github_run_id=kwargs.get("github_run_id"),
        github_run_url=kwargs.get("github_run_url"),
        started_at=kwargs.get("started_at"),
        finished_at=kwargs.get("finished_at"),
        duration_ms=kwargs.get("duration_ms"),
        spec_pr_url=kwargs.get("spec_pr_url"),
        implementation_pr_url=kwargs.get("implementation_pr_url"),
        openspec_change=kwargs.get("openspec_change"),
        created_by=kwargs.get("created_by"),
    )


def new_pipeline_run_id() -> str:
    return str(uuid.uuid4())


def derive_overall_status(stages: Mapping[str, str]) -> str:
    """Use the furthest started stage's status as pipeline overall_status."""
    latest: str | None = None
    for stage in _STAGE_ORDER:
        status = stages.get(stage)
        if status:
            latest = status
    if latest is None:
        return "queued"
    if latest in {"queued", "dispatched"}:
        return "in_progress"
    return latest


# GitHub ignores workflow `env:` assignments to `GITHUB_*`, so a dispatch workflow
# cannot restore the triggering user there: on the runner `GITHUB_ACTOR` is always
# whoever called the dispatch API, i.e. the GitHub App. Dispatch workflows pass the
# real user through these non-reserved names instead.
_ACTOR_ENV_VARS = ("DISPATCH_ACTOR", "REVIEW_ACTOR", "GITHUB_ACTOR")


def resolve_actor(default: str = "github-actions") -> str:
    """Return the user who started this run, or ``default`` when unattended."""
    for name in _ACTOR_ENV_VARS:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return default


def _resolve_supabase() -> tuple[str, str] | None:
    base = os.getenv("CORE_AUTOMATION_SUPABASE_URL", "").strip().rstrip("/")
    key = os.getenv("CORE_AUTOMATION_SUPABASE_API_KEY", "").strip()
    if not base or not key:
        return None
    return base, key


def _github_context_defaults() -> dict[str, str | None]:
    server = os.getenv("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    repo = os.getenv("GITHUB_REPOSITORY")
    run_id = os.getenv("GITHUB_RUN_ID")
    run_url = f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else None
    return {
        "github_run_id": run_id,
        "github_run_url": run_url,
        "workflow_id": os.getenv("GITHUB_WORKFLOW_REF")
        or os.getenv("GITHUB_WORKFLOW")
        or None,
        "created_by": resolve_actor("") or None,
    }


def _pipeline_by_issue_path(repository: str, source_issue_number: int) -> str:
    return (
        "builder_pipeline_runs"
        f"?repository=eq.{quote(repository, safe='')}"
        f"&source_issue_number=eq.{source_issue_number}"
        "&select=pipeline_run_id,spec_pr_url,implementation_pr_url"
        "&order=created_at.desc&limit=1"
    )


def lookup_pipeline_run_id(
    repository: str,
    source_issue_number: int,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_s: float = 10.0,
) -> str | None:
    """Return the existing dashboard pipeline for this issue, if any.

    One pipeline per ``(repository, source_issue_number)``. Interactive Slack
    and CI must reuse that row so a spec agent PR does not fork a second SDLC.
    """
    row = _lookup_pipeline_row(
        repository=repository,
        source_issue_number=source_issue_number,
        base_url=base_url,
        api_key=api_key,
        timeout_s=timeout_s,
    )
    if not row:
        return None
    run_id = row.get("pipeline_run_id")
    return run_id if isinstance(run_id, str) and run_id else None


def lookup_pipeline_by_spec_pr(
    spec_pr_url: str,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any] | None:
    """Return the dashboard pipeline that already recorded this feature PR."""
    return _lookup_pipeline_row(
        spec_pr_url=spec_pr_url,
        base_url=base_url,
        api_key=api_key,
        timeout_s=timeout_s,
    )


def _lookup_pipeline_row(
    *,
    repository: str | None = None,
    source_issue_number: int | None = None,
    spec_pr_url: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any] | None:
    """One GET for the issue-keyed or spec-PR-keyed dashboard pipeline."""
    try:
        if repository is not None:
            if not _REPO_RE.match(repository):
                return None
            if not isinstance(source_issue_number, int) or source_issue_number < 1:
                return None
            path = _pipeline_by_issue_path(repository, source_issue_number)
        else:
            url = (spec_pr_url or "").strip()
            if not _GITHUB_URL_RE.match(url) or "/pull/" not in url:
                return None
            path = (
                "builder_pipeline_runs"
                f"?spec_pr_url=eq.{quote(url, safe='')}"
                "&select=pipeline_run_id,source_issue_number"
                "&order=created_at.desc&limit=1"
            )
        if base_url and api_key:
            resolved = (base_url.rstrip("/"), api_key)
        else:
            resolved = _resolve_supabase()
        if not resolved:
            return None
        supabase_url, key = resolved
        rows = _rest(supabase_url, key, "GET", path, timeout_s=timeout_s)
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return rows[0]
        return None
    except Exception as exc:  # noqa: BLE001 — advisory path must not raise
        logger.warning(
            "builder_pipeline_lookup_failed",
            error_type=type(exc).__name__,
        )
        return None


def _rest(
    base: str,
    key: str,
    method: str,
    path: str,
    *,
    body: Any | None = None,
    prefer: str | None = None,
    timeout_s: float = 10.0,
) -> Any:
    headers = {
        "apikey": key,
        "authorization": f"Bearer {key}",
        "content-type": "application/json",
        "accept": "application/json",
    }
    if prefer:
        headers["prefer"] = prefer
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = request.Request(
        f"{base}/rest/v1/{path}",
        data=data,
        method=method,
        headers=headers,
    )
    with request.urlopen(req, timeout=timeout_s) as resp:  # nosec B310
        raw = resp.read()
        if not raw:
            return None
        return json.loads(raw.decode("utf-8"))


def _latest_stage_row(
    base_url: str,
    api_key: str,
    stage: str,
    pipeline_run_id: str,
    *,
    timeout_s: float = 10.0,
) -> dict[str, Any] | None:
    """Newest row for this stage — attempt is part of the unique key.

    The dashboard inserts ``attempt = latest + 1`` when it dispatches; a
    workflow only knows the default 1. Reporting on 1 wrote a different row
    than the one the dashboard reads. Always reuse the newest attempt, and
    keep its dispatch_inputs when merging an agent snapshot.
    """
    rows = _rest(
        base_url,
        api_key,
        "GET",
        (
            "builder_workflow_runs"
            f"?pipeline_run_id=eq.{quote(pipeline_run_id, safe='')}"
            f"&stage=eq.{quote(stage, safe='')}"
            "&select=attempt,status,dispatch_inputs&order=attempt.desc&limit=1"
        ),
        timeout_s=timeout_s,
    )
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        return rows[0]
    return None


def _attempt_from_row(row: dict[str, Any] | None, fallback: int) -> int:
    if row:
        attempt = row.get("attempt")
        if isinstance(attempt, int) and attempt >= 1:
            return max(attempt, fallback)
    return fallback


def upsert_lifecycle_event(
    event: LifecycleEvent,
    *,
    base_url: str,
    api_key: str,
    timeout_s: float = 10.0,
) -> bool:
    """Write pipeline + stage rows via PostgREST. Returns True on success."""
    # Idempotent: skip if this event_id was already stored.
    existing = _rest(
        base_url,
        api_key,
        "GET",
        f"builder_workflow_runs?event_id=eq.{event.event_id}&select=id&limit=1",
        timeout_s=timeout_s,
    )
    if isinstance(existing, list) and existing:
        return True

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    pipeline_run_id = event.pipeline_run_id
    found = _rest(
        base_url,
        api_key,
        "GET",
        (
            "builder_pipeline_runs"
            f"?pipeline_run_id=eq.{event.pipeline_run_id}"
            "&select=id&limit=1"
        ),
        timeout_s=timeout_s,
    )
    if not (isinstance(found, list) and found):
        by_issue = _rest(
            base_url,
            api_key,
            "GET",
            _pipeline_by_issue_path(event.repository, event.source_issue_number),
            timeout_s=timeout_s,
        )
        if isinstance(by_issue, list) and by_issue:
            reused = by_issue[0].get("pipeline_run_id")
            if isinstance(reused, str) and reused:
                pipeline_run_id = reused
                found = by_issue

    pipeline_patch: dict[str, Any] = {
        "pipeline_run_id": pipeline_run_id,
        "repository": event.repository,
        "source_issue_number": event.source_issue_number,
        "updated_at": now,
    }
    if event.source_issue_url:
        pipeline_patch["source_issue_url"] = event.source_issue_url
    if event.spec_pr_url:
        pipeline_patch["spec_pr_url"] = event.spec_pr_url
    if event.implementation_pr_url:
        pipeline_patch["implementation_pr_url"] = event.implementation_pr_url
    if event.openspec_change:
        pipeline_patch["openspec_change"] = event.openspec_change
    if event.created_by and not is_machine_actor(event.created_by):
        pipeline_patch["created_by"] = event.created_by

    if isinstance(found, list) and found:
        _rest(
            base_url,
            api_key,
            "PATCH",
            f"builder_pipeline_runs?pipeline_run_id=eq.{pipeline_run_id}",
            body=pipeline_patch,
            timeout_s=timeout_s,
        )
    else:
        try:
            _rest(
                base_url,
                api_key,
                "POST",
                "builder_pipeline_runs",
                body={
                    **pipeline_patch,
                    "overall_status": (
                        "failed" if event.status == "failed" else "in_progress"
                    ),
                    "created_at": now,
                },
                prefer="return=minimal",
                timeout_s=timeout_s,
            )
        except error.HTTPError as exc:
            # Unique (repository, source_issue_number): Slack and CI raced.
            if exc.code != 409:
                raise
            by_issue = _rest(
                base_url,
                api_key,
                "GET",
                _pipeline_by_issue_path(event.repository, event.source_issue_number),
                timeout_s=timeout_s,
            )
            reused = (
                by_issue[0].get("pipeline_run_id")
                if isinstance(by_issue, list) and by_issue
                else None
            )
            if not (isinstance(reused, str) and reused):
                raise
            pipeline_run_id = reused

    # RFC 7396 merge treats JSON null as delete — omit unset fields so a later
    # CI write cannot wipe the Slack conversation URL already on the row.
    latest_stage = _latest_stage_row(
        base_url,
        api_key,
        event.stage,
        pipeline_run_id,
        timeout_s=timeout_s,
    )
    stage_row = {
        key: value
        for key, value in {
            "pipeline_run_id": pipeline_run_id,
            "stage": event.stage,
            "status": event.status,
            "attempt": _attempt_from_row(latest_stage, event.attempt),
            "workflow_id": event.workflow_id,
            "github_run_id": event.github_run_id,
            "github_run_url": event.github_run_url,
            "started_at": event.started_at,
            "finished_at": event.finished_at,
            "duration_ms": event.duration_ms,
            "error_summary": event.error_summary,
            "artifact_urls": event.artifact_urls,
            "dispatch_inputs": _merge_dispatch_inputs(
                latest_stage.get("dispatch_inputs") if latest_stage else None,
                event.dispatch_inputs,
            ),
            "event_id": event.event_id,
            "updated_at": now,
        }.items()
        if value is not None
    }
    _rest(
        base_url,
        api_key,
        "POST",
        "builder_workflow_runs?on_conflict=pipeline_run_id,stage,attempt",
        body=stage_row,
        prefer="resolution=merge-duplicates,return=minimal",
        timeout_s=timeout_s,
    )

    stage_rows = _rest(
        base_url,
        api_key,
        "GET",
        (
            "builder_workflow_runs"
            f"?pipeline_run_id=eq.{pipeline_run_id}"
            "&select=stage,status,attempt"
            "&order=attempt.desc"
        ),
        timeout_s=timeout_s,
    )
    latest: dict[str, str] = {}
    if isinstance(stage_rows, list):
        for row in stage_rows:
            stage = row.get("stage")
            status = row.get("status")
            if (
                isinstance(stage, str)
                and isinstance(status, str)
                and stage not in latest
            ):
                latest[stage] = status

    overall = derive_overall_status(latest)
    _rest(
        base_url,
        api_key,
        "PATCH",
        f"builder_pipeline_runs?pipeline_run_id=eq.{pipeline_run_id}",
        body={"overall_status": overall, "updated_at": now},
        timeout_s=timeout_s,
    )
    return True


def _postgrest_error_detail(exc: error.HTTPError) -> str | None:
    """Name the constraint behind a PostgREST failure.

    A 409 covers both unique and foreign-key violations, and this table has four
    unique constraints plus an FK, so the status code alone cannot identify which
    one fired. PostgREST puts the constraint in the response body.
    """
    try:
        body = json.loads(exc.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 — diagnostics must not mask the real error
        return None
    if not isinstance(body, dict):
        return None
    fields = (body.get("code"), body.get("message"), body.get("details"))
    return redact_error_summary(
        " | ".join(str(field) for field in fields if field) or None
    )


def _with_github_defaults(event: LifecycleEvent) -> LifecycleEvent:
    defaults = _github_context_defaults()
    if event.github_run_url:
        # The caller named the run this row belongs to, which for the verifier is
        # a run in quality-automation. Falling back to this workflow's
        # GITHUB_RUN_ID would stamp the row with the hub Spec-to-PR run instead,
        # so a failed verifier resolves that run's success and reads as still
        # running. No id beats the wrong id.
        match = _RUN_URL_ID_RE.search(event.github_run_url)
        defaults["github_run_id"] = match.group(1) if match else None
    data = asdict(event)
    for key, value in defaults.items():
        if data.get(key) is None and value is not None:
            data[key] = value
    return LifecycleEvent(**data)


def record_lifecycle_event(
    event: LifecycleEvent,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_s: float = 10.0,
) -> bool:
    """Persist a lifecycle event. Returns True on success; never raises."""
    try:
        if base_url and api_key:
            resolved = (base_url.rstrip("/"), api_key)
        else:
            resolved = _resolve_supabase()
        if not resolved:
            logger.warning(
                "builder_workflow_run_recorder_skipped",
                reason="missing_supabase_url_or_key",
            )
            return False

        url, key = resolved
        enriched = _with_github_defaults(event)
        # Non-terminal syncs repeat (agent lifecycle mirrors every status), so
        # only DM when the stage actually moved; terminal statuses always DM —
        # the caller's notify gating already prevents double alerts there.
        previous_status = ""
        if event.status not in _TERMINAL_STATUSES:
            try:
                latest = _latest_stage_row(
                    url,
                    key,
                    event.stage,
                    enriched.pipeline_run_id,
                    timeout_s=timeout_s,
                )
                previous_status = str(latest.get("status") or "") if latest else ""
            except Exception:  # noqa: BLE001 — fail open: record, and DM
                previous_status = ""
        recorded = upsert_lifecycle_event(
            enriched,
            base_url=url,
            api_key=key,
            timeout_s=timeout_s,
        )
        if recorded and (
            event.status in _TERMINAL_STATUSES or previous_status != event.status
        ):
            notify_workflow_finished(enriched)
        if recorded and event.status in _DONE_STATUSES:
            cancel_superseded_stage_jobs(
                pipeline_run_id=enriched.pipeline_run_id,
                done_stage=event.stage,
                status=event.status,
                repository=event.repository,
                source_issue_number=event.source_issue_number,
                keep_job_id=(enriched.dispatch_inputs or {}).get("ci_browser_job_id"),
                keep_github_run_id=enriched.github_run_id,
                keep_session_id=_session_id_from_run_url(enriched.github_run_url),
                base_url=url,
                api_key=key,
                timeout_s=timeout_s,
            )
        return recorded
    except error.HTTPError as exc:
        logger.warning(
            "builder_workflow_run_recorder_http_error",
            status=exc.code,
            detail=_postgrest_error_detail(exc),
        )
        return False
    except Exception as exc:  # noqa: BLE001 — advisory path must not raise
        logger.warning(
            "builder_workflow_run_recorder_failed",
            error_type=type(exc).__name__,
        )
        return False


def record_interactive_stage(
    *,
    stage: str,
    repository: str,
    source_issue_number: int,
    status: str = "completed",
    pipeline_run_id: str | None = None,
    spec_pr_url: str | None = None,
    implementation_pr_url: str | None = None,
    openspec_change: str | None = None,
    created_by: str | None = None,
    github_run_url: str | None = None,
    artifact_urls: list[str] | None = None,
    error_summary: str | None = None,
    dispatch_inputs: Mapping[str, Any] | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> tuple[str, bool]:
    """Lookup-or-mint a pipeline id and write one stage. Never raises.

    Returns ``(pipeline_run_id, recorded)``. Interactive Slack agents use this
    so a spec-coder / verifier run lands on the same dashboard row as CI.
    ``github_run_url`` is the dashboard conversation (or Slack permalink) for
    that interactive run — there is no GitHub Actions run to link.
    """
    run_id = (pipeline_run_id or "").strip()
    try:
        if not run_id:
            run_id = (
                lookup_pipeline_run_id(
                    repository,
                    source_issue_number,
                    base_url=base_url,
                    api_key=api_key,
                )
                or new_pipeline_run_id()
            )
        event = build_lifecycle_event(
            stage=stage,
            status=status,
            repository=repository,
            source_issue_number=source_issue_number,
            pipeline_run_id=run_id,
            source_issue_url=f"https://github.com/{repository}/issues/{source_issue_number}",
            spec_pr_url=spec_pr_url or None,
            implementation_pr_url=implementation_pr_url or None,
            openspec_change=openspec_change or None,
            created_by=created_by,
            workflow_id=created_by,
            github_run_url=github_run_url or None,
            artifact_urls=artifact_urls,
            error_summary=error_summary,
            dispatch_inputs=dispatch_inputs
            or {
                "repository": repository,
                "issue_number": str(source_issue_number),
            },
        )
        return run_id, record_lifecycle_event(event, base_url=base_url, api_key=api_key)
    except Exception as exc:  # noqa: BLE001 — advisory path must not raise
        logger.warning(
            "builder_interactive_stage_failed",
            error_type=type(exc).__name__,
        )
        return run_id, False


def _find_quality_check_row(
    base_url: str,
    api_key: str,
    *,
    pipeline_run_id: str | None = None,
    github_run_id: str | None = None,
    ci_browser_job_id: str | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any] | None:
    """Return the newest dashboard quality_check row for this dispatch, if any.

    Explore checks are inserted with ``pipeline_run_id`` NULL (no SDLC parent).
    The hub correlation id is stored on ``dispatch_inputs.pipeline_run_id``.
    """
    for column, value in (
        ("pipeline_run_id", pipeline_run_id),
        ("github_run_id", github_run_id),
        ("dispatch_inputs->>pipeline_run_id", pipeline_run_id),
        ("dispatch_inputs->>ci_browser_job_id", ci_browser_job_id),
    ):
        if not value:
            continue
        rows = _rest(
            base_url,
            api_key,
            "GET",
            (
                "builder_workflow_runs"
                f"?stage=eq.quality_check"
                f"&{column}=eq.{quote(value, safe='')}"
                "&select=id,pipeline_run_id,status,github_run_id,github_run_url,attempt,started_at,dispatch_inputs"
                "&order=attempt.desc&limit=1"
            ),
            timeout_s=timeout_s,
        )
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return rows[0]
    return None


def _pipeline_row_exists(
    base_url: str,
    api_key: str,
    pipeline_run_id: str,
    *,
    timeout_s: float = 10.0,
) -> bool:
    rows = _rest(
        base_url,
        api_key,
        "GET",
        (
            "builder_pipeline_runs"
            f"?pipeline_run_id=eq.{quote(pipeline_run_id, safe='')}"
            "&select=id&limit=1"
        ),
        timeout_s=timeout_s,
    )
    return isinstance(rows, list) and bool(rows)


def _insert_quality_check_row(
    base_url: str,
    api_key: str,
    *,
    status: str,
    pipeline_run_id: str | None,
    github_run_id: str | None,
    github_run_url: str | None,
    dispatch_inputs: dict[str, str],
    error_summary: str | None,
    artifact_urls: list[str],
    timeout_s: float,
) -> bool:
    """Create a quality_check row when the dashboard dispatch insert was skipped."""
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    parent_id = None
    if pipeline_run_id and _pipeline_row_exists(
        base_url, api_key, pipeline_run_id, timeout_s=timeout_s
    ):
        parent_id = pipeline_run_id
    body: dict[str, Any] = {
        "stage": "quality_check",
        "status": status,
        "attempt": 1,
        "workflow_id": "web-quality-check-dispatch.yml",
        "dispatch_inputs": dispatch_inputs,
        "event_id": str(uuid.uuid4()),
        "started_at": now,
        "updated_at": now,
        "artifact_urls": artifact_urls,
    }
    if parent_id:
        body["pipeline_run_id"] = parent_id
    if github_run_id:
        body["github_run_id"] = github_run_id
    if github_run_url:
        body["github_run_url"] = github_run_url
    if status in {"completed", "failed", "cancelled"}:
        body["finished_at"] = now
    if error_summary:
        body["error_summary"] = error_summary
    _rest(
        base_url,
        api_key,
        "POST",
        "builder_workflow_runs",
        body=body,
        prefer="return=minimal",
        timeout_s=timeout_s,
    )
    if parent_id:
        _refresh_pipeline_overall_status(
            base_url, api_key, parent_id, timeout_s=timeout_s
        )
    return True


def _refresh_pipeline_overall_status(
    base_url: str,
    api_key: str,
    pipeline_run_id: str,
    *,
    timeout_s: float = 10.0,
) -> None:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    stage_rows = _rest(
        base_url,
        api_key,
        "GET",
        (
            "builder_workflow_runs"
            f"?pipeline_run_id=eq.{quote(pipeline_run_id, safe='')}"
            "&select=stage,status,attempt"
            "&order=attempt.desc"
        ),
        timeout_s=timeout_s,
    )
    latest: dict[str, str] = {}
    if isinstance(stage_rows, list):
        for row in stage_rows:
            stage = row.get("stage")
            status = row.get("status")
            if (
                isinstance(stage, str)
                and isinstance(status, str)
                and stage not in latest
            ):
                latest[stage] = status
    overall = derive_overall_status(latest)
    _rest(
        base_url,
        api_key,
        "PATCH",
        f"builder_pipeline_runs?pipeline_run_id=eq.{quote(pipeline_run_id, safe='')}",
        body={"overall_status": overall, "updated_at": now},
        timeout_s=timeout_s,
    )


def _pipeline_notify_context(
    base_url: str,
    api_key: str,
    pipeline_run_id: str,
    *,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Issue + initiator context for a Slack alert about this pipeline."""
    rows = _rest(
        base_url,
        api_key,
        "GET",
        (
            "builder_pipeline_runs"
            f"?pipeline_run_id=eq.{quote(pipeline_run_id, safe='')}"
            "&select=repository,source_issue_number,source_issue_url,"
            "created_by,spec_pr_url,implementation_pr_url"
            "&limit=1"
        ),
        timeout_s=timeout_s,
    )
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        return rows[0]
    return {}


def _notify_builder_stage_finished(
    base_url: str,
    api_key: str,
    *,
    stage: str,
    status: str,
    pipeline_run_id: str | None,
    github_run_url: str | None,
    error_summary: str | None,
    dispatch_inputs: Mapping[str, Any] | None,
    created_by: str | None,
    timeout_s: float,
) -> None:
    """DM the initiator when a builder stage reaches a terminal state.

    Advisory: never raises. Repository/issue come from dispatch inputs or the
    pipeline row; the initiator email comes from ``created_by``, the pipeline
    row, or the dispatch actor env vars. Explore checks can run without a
    source issue — they still notify, with the target URL in place of the
    issue link.
    """
    try:
        inputs = sanitize_dispatch_inputs(dispatch_inputs)
        info: dict[str, Any] = {}
        if pipeline_run_id:
            info = _pipeline_notify_context(
                base_url, api_key, pipeline_run_id, timeout_s=timeout_s
            )
        repository = (
            inputs.get("repository")
            or str(info.get("repository") or "")
            or os.getenv("TARGET_REPOSITORY")
            or os.getenv("REPOSITORY")
            or ""
        ).strip()
        issue_raw = (
            inputs.get("issue_number")
            or info.get("source_issue_number")
            or os.getenv("SOURCE_ISSUE_NUMBER")
            or os.getenv("ISSUE_NUMBER")
            or ""
        )
        try:
            issue_number = int(str(issue_raw).strip())
        except (TypeError, ValueError):
            issue_number = 0
        if not repository:
            logger.info(
                "builder_workflow_slack_notify_skipped",
                reason="no_repository_context",
                stage=stage,
            )
            return
        actor = (
            (created_by or "").strip()
            or str(info.get("created_by") or "").strip()
            or resolve_actor("")
            or None
        )
        source_issue_url = info.get("source_issue_url")
        if issue_number >= 1:
            event = build_lifecycle_event(
                stage=stage,
                status=status,
                repository=repository,
                source_issue_number=issue_number,
                pipeline_run_id=pipeline_run_id,
                github_run_url=github_run_url or None,
                error_summary=error_summary,
                dispatch_inputs=inputs,
                created_by=actor,
                source_issue_url=(
                    str(source_issue_url)
                    if isinstance(source_issue_url, str) and source_issue_url
                    else None
                ),
                spec_pr_url=(
                    str(info.get("spec_pr_url")) if info.get("spec_pr_url") else None
                ),
                implementation_pr_url=(
                    str(info.get("implementation_pr_url"))
                    if info.get("implementation_pr_url")
                    else None
                ),
            )
        else:
            # Issue-less explore run: build_lifecycle_event requires an issue,
            # so assemble the event directly (0 = no source issue to link).
            event = LifecycleEvent(
                event_id=str(uuid.uuid4()),
                pipeline_run_id=pipeline_run_id or str(uuid.uuid4()),
                stage=stage,
                status=status,
                repository=repository,
                source_issue_number=0,
                timestamp=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                github_run_url=github_run_url or None,
                error_summary=redact_error_summary(error_summary),
                dispatch_inputs=inputs,
                created_by=actor,
            )
        notify_workflow_finished(event)
    except Exception as exc:  # noqa: BLE001 — advisory path must not raise
        logger.warning(
            "builder_workflow_slack_notify_failed",
            error_type=type(exc).__name__,
        )


def _notify_cancelled_stages(
    base_url: str,
    api_key: str,
    *,
    rows: Any,
    pipeline_run_id: str,
    error_summary: str | None,
    timeout_s: float,
) -> None:
    """DM the initiator once per stage a cancel actually swept."""
    if not isinstance(rows, list):
        return
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        stage = row.get("stage")
        if not isinstance(stage, str) or stage in seen or stage not in STAGES:
            continue
        seen.add(stage)
        github_run_url = row.get("github_run_url")
        _notify_builder_stage_finished(
            base_url,
            api_key,
            stage=stage,
            status="cancelled",
            pipeline_run_id=pipeline_run_id,
            github_run_url=str(github_run_url) if github_run_url else None,
            error_summary=error_summary,
            dispatch_inputs=(
                row.get("dispatch_inputs")
                if isinstance(row.get("dispatch_inputs"), dict)
                else None
            ),
            created_by=None,
            timeout_s=timeout_s,
        )


def previous_stages(stage: str) -> tuple[str, ...]:
    """SDLC stages that run before *stage*. Empty for issue_to_spec."""
    try:
        index = _STAGE_ORDER.index(stage)
    except ValueError:
        return ()
    return _STAGE_ORDER[:index]


def _session_id_from_run_url(url: str | None) -> str | None:
    if not url:
        return None
    match = _CONVERSATION_SESSION_RE.search(url)
    return match.group(1) if match else None


def _interactive_conversation_url() -> str | None:
    """Dashboard conversation for this Slack thread — the analog of a GHA run."""
    try:
        from slack_orchestrator.callbacks import get_thread_id_from_context

        session_id = (get_thread_id_from_context() or "").strip()
    except Exception:  # noqa: BLE001 — advisory link
        return None
    if (
        not session_id
        or session_id == "default"
        or not re.fullmatch(r"[A-Za-z0-9._\-]{1,128}", session_id)
    ):
        return None
    try:
        from src.config.settings import settings

        base = (settings.DASHBOARD_URL or "").strip().rstrip("/")
    except Exception:  # noqa: BLE001 — advisory link
        return None
    if not base.startswith("https://"):
        return None
    return f"{base}/conversations/{quote(session_id, safe='.-_')}"


def _row_has_stage_deliverable(stage: str, row: Mapping[str, Any] | None) -> bool:
    if not row:
        return False
    if stage == "issue_to_spec":
        url = row.get("spec_pr_url")
    elif stage == "spec_to_pr":
        url = row.get("implementation_pr_url")
    else:
        return False
    return isinstance(url, str) and bool(url.strip())


def stage_deliverable_exists(
    stage: str,
    repository: str,
    source_issue_number: int,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_s: float = 10.0,
) -> bool:
    """True when this issue's pipeline already has the stage's PR URL."""
    row = _lookup_pipeline_row(
        repository=repository,
        source_issue_number=source_issue_number,
        base_url=base_url,
        api_key=api_key,
        timeout_s=timeout_s,
    )
    return _row_has_stage_deliverable(stage, row)


def _github_run_target(
    *,
    stage: str,
    github_run_id: str | None,
    github_run_url: str | None,
) -> tuple[str, str, str] | None:
    """Return ``(owner, repo, run_id)`` for a cancellable hub Actions run."""
    if github_run_url:
        match = _ACTIONS_RUN_RE.search(github_run_url)
        if match:
            owner, repo, run_id = match.group(1), match.group(2), match.group(3)
            if f"{owner}/{repo}" in _CANCELABLE_HUB_REPOS:
                return owner, repo, run_id
            return None
    run_id = (github_run_id or "").strip()
    if not run_id.isdigit():
        return None
    hub = _HUB_BY_STAGE.get(stage)
    if not hub:
        return None
    owner, repo = hub
    if f"{owner}/{repo}" not in _CANCELABLE_HUB_REPOS:
        return None
    return owner, repo, run_id


def _cancel_github_actions_run(owner: str, repo: str, run_id: str) -> None:
    token = (os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN") or "").strip()
    if not token:
        try:
            from src.utils.github_app_auth import resolve_token

            token = resolve_token(owner) or ""
        except Exception:  # noqa: BLE001 — advisory cancel
            return
    if not token:
        return
    req = request.Request(
        f"https://api.github.com/repos/{owner}/{repo}/actions/runs/{run_id}/cancel",
        method="POST",
        data=b"",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with request.urlopen(req, timeout=10):  # nosec B310
            pass
    except error.HTTPError as exc:
        if exc.code not in {202, 409}:
            logger.warning(
                "builder_superseded_github_cancel_failed",
                status=exc.code,
                owner=owner,
                repo=repo,
            )
    except Exception as exc:  # noqa: BLE001 — advisory cancel
        logger.warning(
            "builder_superseded_github_cancel_failed",
            error_type=type(exc).__name__,
        )


def _stages_to_stop(done_stage: str, status: str) -> list[str]:
    stages = list(previous_stages(done_stage))
    if status in _DONE_STATUSES:
        stages.append(done_stage)
    return stages


def _collect_superseded_targets(
    rows: Any,
    *,
    keep_run: str,
    keep_session: str,
) -> tuple[set[str], set[tuple[str, str, str]]]:
    session_ids: set[str] = set()
    github_targets: set[tuple[str, str, str]] = set()
    if not isinstance(rows, list):
        return session_ids, github_targets
    for row in rows:
        if not isinstance(row, dict):
            continue
        session = _session_id_from_run_url(str(row.get("github_run_url") or "") or None)
        if session and session != keep_session:
            session_ids.add(session)
        inputs = row.get("dispatch_inputs")
        if isinstance(inputs, dict):
            nested = _session_id_from_run_url(str(inputs.get("session_id") or ""))
            raw_session = str(inputs.get("session_id") or "").strip()
            if nested and nested != keep_session:
                session_ids.add(nested)
            elif (
                raw_session
                and raw_session != keep_session
                and re.fullmatch(r"[A-Za-z0-9._\-]{1,128}", raw_session)
            ):
                session_ids.add(raw_session)
        target = _github_run_target(
            stage=str(row.get("stage") or ""),
            github_run_id=(
                str(row.get("github_run_id"))
                if row.get("github_run_id") is not None
                else None
            ),
            github_run_url=str(row.get("github_run_url") or "") or None,
        )
        if target and target[2] != keep_run:
            github_targets.add(target)
    return session_ids, github_targets


def cancel_superseded_stage_jobs(
    *,
    pipeline_run_id: str,
    done_stage: str,
    status: str,
    repository: str | None = None,
    source_issue_number: int | None = None,
    keep_job_id: str | None = None,
    keep_github_run_id: str | None = None,
    keep_session_id: str | None = None,
    error_summary: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_s: float = 10.0,
) -> bool:
    """Stop leftover CI / conversation jobs for earlier (or same) stages.

    When a spec PR already exists, Issue-to-Spec CI and Slack conversations
    are redundant. Never raises.
    """
    try:
        run_id = (pipeline_run_id or "").strip()
        stages = [stage for stage in _stages_to_stop(done_stage, status) if stage]
        if not run_id or not stages:
            return False
        if base_url and api_key:
            resolved = (base_url.rstrip("/"), api_key)
        else:
            resolved = _resolve_supabase()
        if not resolved:
            return False
        url, key = resolved
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        reason = redact_error_summary(error_summary) or _SUPERSEDED_REASON
        keep_job = (keep_job_id or "").strip()
        keep_run = (keep_github_run_id or "").strip()
        keep_session = (keep_session_id or "").strip()
        stage_filter = ",".join(stages)
        repo = (repository or "").strip()
        issue = source_issue_number
        issue_key = repo and isinstance(issue, int) and issue > 0

        rows = _rest(
            url,
            key,
            "GET",
            (
                "builder_workflow_runs"
                f"?pipeline_run_id=eq.{quote(run_id, safe='')}"
                f"&stage=in.({stage_filter})"
                "&select=id,stage,status,github_run_id,github_run_url,dispatch_inputs"
            ),
            timeout_s=timeout_s,
        )
        all_rows: list[Any] = list(rows) if isinstance(rows, list) else []
        if issue_key:
            pipes = _rest(
                url,
                key,
                "GET",
                (
                    "builder_pipeline_runs"
                    f"?repository=eq.{quote(repo, safe='')}"
                    f"&source_issue_number=eq.{issue}"
                    "&select=pipeline_run_id"
                ),
                timeout_s=timeout_s,
            )
            extra_ids = [
                pid
                for pipe in (pipes if isinstance(pipes, list) else [])
                if isinstance(pipe, dict)
                for pid in [pipe.get("pipeline_run_id")]
                if isinstance(pid, str) and pid and pid != run_id
            ]
            if extra_ids:
                extra_rows = _rest(
                    url,
                    key,
                    "GET",
                    (
                        "builder_workflow_runs"
                        f"?pipeline_run_id=in.({','.join(quote(pid, safe='') for pid in extra_ids)})"
                        f"&stage=in.({stage_filter})"
                        "&select=id,stage,status,github_run_id,github_run_url,dispatch_inputs"
                    ),
                    timeout_s=timeout_s,
                )
                if isinstance(extra_rows, list):
                    all_rows.extend(extra_rows)

        session_ids, github_targets = _collect_superseded_targets(
            all_rows, keep_run=keep_run, keep_session=keep_session
        )

        job_patch = {
            "status": "cancelled",
            "result_text": reason,
            "updated_at": now,
        }
        for stage in stages:
            job_path = (
                "ci_browser_jobs"
                f"?dashboard->>pipeline_run_id=eq.{quote(run_id, safe='')}"
                f"&dashboard->>stage=eq.{quote(stage, safe='')}"
                f"&status=in.({','.join(_LIVE_JOB_STATUSES)})"
            )
            if keep_job:
                job_path += f"&id=neq.{quote(keep_job, safe='')}"
            _rest(
                url,
                key,
                "PATCH",
                job_path,
                body=job_patch,
                prefer="return=minimal",
                timeout_s=timeout_s,
            )
            if issue_key:
                issue_job_path = (
                    "ci_browser_jobs"
                    f"?dashboard->>repository=eq.{quote(repo, safe='')}"
                    f"&dashboard->>source_issue_number=eq.{quote(str(issue), safe='')}"
                    f"&dashboard->>stage=eq.{quote(stage, safe='')}"
                    f"&status=in.({','.join(_LIVE_JOB_STATUSES)})"
                )
                if keep_job:
                    issue_job_path += f"&id=neq.{quote(keep_job, safe='')}"
                _rest(
                    url,
                    key,
                    "PATCH",
                    issue_job_path,
                    body=job_patch,
                    prefer="return=minimal",
                    timeout_s=timeout_s,
                )

        previous = list(previous_stages(done_stage))
        if previous:
            patch: dict[str, Any] = {
                "status": "cancelled",
                "error_summary": reason,
                "finished_at": now,
                "updated_at": now,
            }
            _rest(
                url,
                key,
                "PATCH",
                (
                    "builder_workflow_runs"
                    f"?pipeline_run_id=eq.{quote(run_id, safe='')}"
                    f"&stage=in.({','.join(previous)})"
                    f"&status=in.({','.join(_STOPPABLE_LEFTOVER_STATUSES)})"
                ),
                body=patch,
                prefer="return=minimal",
                timeout_s=timeout_s,
            )

        for session in session_ids:
            for column in ("session_id", "thread_ts"):
                _rest(
                    url,
                    key,
                    "PATCH",
                    (f"slack_in_flight_turns?{column}=eq.{quote(session, safe='')}"),
                    body={
                        "stop_requested": True,
                        "stop_requested_by": "builder",
                        "updated_at": now,
                    },
                    prefer="return=minimal",
                    timeout_s=timeout_s,
                )

        for owner, repo_name, gh_run_id in github_targets:
            _cancel_github_actions_run(owner, repo_name, gh_run_id)

        if previous:
            _refresh_pipeline_overall_status(url, key, run_id, timeout_s=timeout_s)
        return True
    except Exception as exc:  # noqa: BLE001 — advisory path must not raise
        logger.warning(
            "builder_superseded_cancel_failed",
            error_type=type(exc).__name__,
        )
        return False


def claim_interactive_builder_stage(
    *,
    repository: str,
    source_issue_number: int,
    stage: str,
    base_url: str | None = None,
    api_key: str | None = None,
) -> None:
    """Stamp this Slack conversation on the builder row, or stop if the stage is done.

    Skip GitHub Actions CI. Never raises. Never writes ``in_progress`` over a
    stage that already has its deliverable PR.
    """
    try:
        from src.utils.issue_to_pr_ci_mode import is_ci_mode

        if is_ci_mode() or stage not in STAGES:
            return
        if not _REPO_RE.match(repository):
            return
        if not isinstance(source_issue_number, int) or source_issue_number < 1:
            return
        conversation_url = _interactive_conversation_url()
        session_id = _session_id_from_run_url(conversation_url)
        if not conversation_url or not session_id:
            return
        if base_url and api_key:
            resolved = (base_url.rstrip("/"), api_key)
        else:
            resolved = _resolve_supabase()
        if not resolved:
            return
        url, key = resolved
        row = _lookup_pipeline_row(
            repository=repository,
            source_issue_number=source_issue_number,
            base_url=url,
            api_key=key,
        )
        if _row_has_stage_deliverable(stage, row):
            run_id = row.get("pipeline_run_id") if row else None
            if isinstance(run_id, str) and run_id:
                cancel_superseded_stage_jobs(
                    pipeline_run_id=run_id,
                    done_stage=stage,
                    status="completed",
                    repository=repository,
                    source_issue_number=source_issue_number,
                    base_url=url,
                    api_key=key,
                )
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            for column in ("session_id", "thread_ts"):
                _rest(
                    url,
                    key,
                    "PATCH",
                    f"slack_in_flight_turns?{column}=eq.{quote(session_id, safe='')}",
                    body={
                        "stop_requested": True,
                        "stop_requested_by": "builder",
                        "updated_at": now,
                    },
                    prefer="return=minimal",
                )
            return
        created_by = "spec_coder_agent" if stage == "spec_to_pr" else "spec_agent"
        run_id = row.get("pipeline_run_id") if row else None
        record_interactive_stage(
            stage=stage,
            repository=repository,
            source_issue_number=source_issue_number,
            status="in_progress",
            pipeline_run_id=run_id if isinstance(run_id, str) and run_id else None,
            created_by=created_by,
            github_run_url=conversation_url,
            dispatch_inputs={
                "repository": repository,
                "issue_number": str(source_issue_number),
                "session_id": session_id,
            },
            base_url=url,
            api_key=key,
        )
    except Exception as exc:  # noqa: BLE001 — advisory path must not raise
        logger.warning(
            "claim_interactive_builder_stage_failed",
            error_type=type(exc).__name__,
        )


def cancel_active_stages(
    *,
    repository: str | None = None,
    source_issue_number: int | str | None = None,
    pipeline_run_id: str | None = None,
    error_summary: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_s: float = 10.0,
) -> bool:
    """Mark every still-active stage of one pipeline cancelled. Never raises.

    A cancelled GitHub Actions run is killed mid-step, so the agent process can
    never report its own terminal status: the newest row stays ``in_progress`` and
    the dashboard keeps the pipeline on "Running" until the stale rule ages it out.
    Only active rows are patched, so a stage that already finished keeps its result.
    """
    try:
        run_id = (pipeline_run_id or os.getenv("PIPELINE_RUN_ID") or "").strip()
        if base_url and api_key:
            resolved = (base_url.rstrip("/"), api_key)
        else:
            resolved = _resolve_supabase()
        if not resolved:
            logger.warning(
                "builder_cancel_recorder_skipped",
                reason="missing_supabase_url_or_key",
            )
            return False
        url, key = resolved

        if not run_id:
            # Label-triggered runs carry no correlation id, so fall back to the
            # pipeline the runner already opened for this issue. Never mint a new
            # one: a cancelled run has nothing to report on a pipeline of its own.
            repo = (
                repository
                or os.getenv("REPOSITORY")
                or os.getenv("TARGET_REPOSITORY")
                or ""
            ).strip()
            issue = str(
                source_issue_number
                if source_issue_number is not None
                else os.getenv("ISSUE_NUMBER") or os.getenv("SOURCE_ISSUE_NUMBER") or ""
            ).strip()
            if repo and issue.isdigit():
                run_id = (
                    lookup_pipeline_run_id(
                        repo,
                        int(issue),
                        base_url=url,
                        api_key=key,
                        timeout_s=timeout_s,
                    )
                    or ""
                )
        if not run_id:
            logger.warning("builder_cancel_recorder_skipped", reason="no_pipeline")
            return False

        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        patch: dict[str, Any] = {
            "status": "cancelled",
            "finished_at": now,
            "updated_at": now,
        }
        summary = redact_error_summary(error_summary)
        if summary:
            patch["error_summary"] = summary
        # Read the rows about to be swept so the initiator can be alerted for
        # exactly the stages this cancel actually moved; a stage the dashboard
        # already stopped is terminal and no longer matches.
        active_rows = _rest(
            url,
            key,
            "GET",
            (
                "builder_workflow_runs"
                f"?pipeline_run_id=eq.{quote(run_id, safe='')}"
                f"&status=in.({','.join(_ACTIVE_STATUSES)})"
                "&select=id,stage,status,github_run_url,dispatch_inputs"
                "&order=attempt.desc"
            ),
            timeout_s=timeout_s,
        )
        _rest(
            url,
            key,
            "PATCH",
            (
                "builder_workflow_runs"
                f"?pipeline_run_id=eq.{quote(run_id, safe='')}"
                f"&status=in.({','.join(_ACTIVE_STATUSES)})"
            ),
            body=patch,
            prefer="return=minimal",
            timeout_s=timeout_s,
        )
        _refresh_pipeline_overall_status(url, key, run_id, timeout_s=timeout_s)
        _notify_cancelled_stages(
            url,
            key,
            rows=active_rows,
            pipeline_run_id=run_id,
            error_summary=summary,
            timeout_s=timeout_s,
        )
        return True
    except Exception as exc:  # noqa: BLE001 — advisory path must not raise
        logger.warning(
            "builder_cancel_recorder_failed",
            error_type=type(exc).__name__,
        )
        return False


# Mirrors _TERMINAL in scripts.workflow_runs.slack_notify.
_TERMINAL_STATUSES = frozenset({"completed", "failed", "skipped", "cancelled"})


def record_quality_check_outcome(
    *,
    status: str,
    error_summary: str | None = None,
    artifact_urls: list[str] | None = None,
    dispatch_inputs: Mapping[str, Any] | None = None,
    pipeline_run_id: str | None = None,
    github_run_id: str | None = None,
    created_by: str | None = None,
    notify: bool = False,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_s: float = 10.0,
) -> bool:
    """Update or insert the dashboard quality_check row. Returns True on success.

    With ``notify=True`` a status change also DMs the initiating user on
    Slack. Callers that dual-write a sibling stage (verifier ↔ quality_check)
    keep the default so the user gets one alert, from the stage row.
    """
    try:
        if status not in STATUSES:
            return False
        run_id = (pipeline_run_id or os.getenv("PIPELINE_RUN_ID") or "").strip() or None
        github_run_id = (
            (
                github_run_id
                if github_run_id is not None
                else os.getenv("GITHUB_RUN_ID") or ""
            )
            or ""
        ).strip() or None
        inputs = sanitize_dispatch_inputs(dispatch_inputs)
        job_id = (inputs.get("ci_browser_job_id") or "").strip() or None
        if not run_id and not github_run_id and not job_id:
            return False

        if base_url and api_key:
            resolved = (base_url.rstrip("/"), api_key)
        else:
            resolved = _resolve_supabase()
        if not resolved:
            logger.warning(
                "builder_quality_check_recorder_skipped",
                reason="missing_supabase_url_or_key",
            )
            return False

        url, key = resolved
        row = _find_quality_check_row(
            url,
            key,
            pipeline_run_id=run_id,
            github_run_id=github_run_id,
            ci_browser_job_id=job_id,
            timeout_s=timeout_s,
        )
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        github_defaults = _github_context_defaults()
        github_run_url = github_defaults.get("github_run_url")
        if run_id:
            inputs.setdefault("pipeline_run_id", run_id)
        if not row:
            recorded = _insert_quality_check_row(
                url,
                key,
                status=status,
                pipeline_run_id=run_id,
                github_run_id=github_run_id,
                github_run_url=github_run_url,
                dispatch_inputs=inputs,
                error_summary=redact_error_summary(error_summary),
                artifact_urls=sanitize_artifact_urls(artifact_urls),
                timeout_s=timeout_s,
            )
            notify_inputs = inputs
            notify_run_id = run_id
            notify_run_url = github_run_url
        else:
            patch: dict[str, Any] = {"status": status, "updated_at": now}
            if status in {"completed", "failed", "cancelled"}:
                patch["finished_at"] = now
            if error_summary:
                patch["error_summary"] = redact_error_summary(error_summary)
            if artifact_urls:
                patch["artifact_urls"] = sanitize_artifact_urls(artifact_urls)
            merged_inputs = _merge_dispatch_inputs(row.get("dispatch_inputs"), inputs)
            if inputs:
                patch["dispatch_inputs"] = merged_inputs
            if github_run_id and not row.get("github_run_id"):
                patch["github_run_id"] = github_run_id
            if github_run_url and not row.get("github_run_url"):
                patch["github_run_url"] = github_run_url

            row_id = row.get("id")
            if not isinstance(row_id, str):
                return False
            _rest(
                url,
                key,
                "PATCH",
                f"builder_workflow_runs?id=eq.{quote(row_id, safe='')}",
                body=patch,
                timeout_s=timeout_s,
            )

            pipeline_id = row.get("pipeline_run_id")
            if isinstance(pipeline_id, str) and pipeline_id:
                _refresh_pipeline_overall_status(
                    url, key, pipeline_id, timeout_s=timeout_s
                )
            recorded = True
            notify_inputs = merged_inputs
            notify_run_id = (
                pipeline_id if isinstance(pipeline_id, str) and pipeline_id else run_id
            )
            row_run_url = row.get("github_run_url")
            notify_run_url = (
                str(row_run_url)
                if isinstance(row_run_url, str) and row_run_url
                else github_run_url
            )
        if recorded and notify and status != "unknown":
            # Non-terminal syncs repeat, so they only DM on a real transition;
            # terminal statuses always DM — the caller's notify flag already
            # prevents double alerts between sync and finalize there.
            status_changed = row is None or str(row.get("status") or "") != status
            if status in _TERMINAL_STATUSES or status_changed:
                _notify_builder_stage_finished(
                    url,
                    key,
                    stage="quality_check",
                    status=status,
                    pipeline_run_id=notify_run_id,
                    github_run_url=notify_run_url,
                    error_summary=error_summary,
                    dispatch_inputs=notify_inputs,
                    created_by=created_by,
                    timeout_s=timeout_s,
                )
        return recorded
    except Exception as exc:  # noqa: BLE001 — advisory path must not raise
        logger.warning(
            "builder_quality_check_recorder_failed",
            error_type=type(exc).__name__,
        )
        return False


def record_from_env(
    *,
    stage: str,
    status: str,
    repository: str | None = None,
    source_issue_number: int | str | None = None,
    pipeline_run_id: str | None = None,
    **kwargs: Any,
) -> bool:
    """Build + record using GITHUB_* / workflow input env vars when available."""
    try:
        repo = repository or os.getenv("REPOSITORY") or os.getenv("TARGET_REPOSITORY")
        issue_raw = source_issue_number
        if issue_raw is None:
            issue_raw = os.getenv("ISSUE_NUMBER") or os.getenv("SOURCE_ISSUE_NUMBER")
        if not repo or issue_raw is None:
            logger.warning(
                "builder_workflow_run_recorder_skipped", reason="missing_repo_or_issue"
            )
            return False
        issue_number = int(issue_raw)
        run_id = pipeline_run_id or os.getenv("PIPELINE_RUN_ID") or None
        event = build_lifecycle_event(
            stage=stage,
            status=status,
            repository=repo,
            source_issue_number=issue_number,
            pipeline_run_id=run_id,
            **kwargs,
        )
        return record_lifecycle_event(event)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "builder_workflow_run_recorder_failed",
            error_type=type(exc).__name__,
        )
        return False
