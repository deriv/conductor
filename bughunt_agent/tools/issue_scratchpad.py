"""Per-session working memory for extracted and filed bughunt issues."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

from src.logging import get_logger
from src.tools.session_workspace_files import (
    read_workspace_file,
    write_workspace_file,
)
from src.utils.session_workspace import current_session_workspace

from ..schemas.issue import Issue

logger = get_logger(__name__)

# Subdirectory (under the per-session workspace) holding one JSON + one Markdown
# scratchpad per transcript. Deterministic path so persist/read can find it from
# ``transcript_id`` alone.
_SCRATCHPAD_DIR = "bughunt_issues"


@dataclass(frozen=True)
class StagedIssues:
    """Result of loading the scratchpad file for a transcript."""

    found: bool
    issues: list[dict[str, Any]]
    reason: str = ""
    partial: bool = False
    failures: list[dict[str, Any]] = field(default_factory=list)
    progress: dict[str, Any] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return len(self.issues)


def _safe_transcript_id(transcript_id: str) -> str:
    """Return a filesystem-safe token for a transcript id (defensive)."""
    tid = (transcript_id or "").strip()
    # transcript ids are uuids, but guard against path separators regardless.
    return tid.replace("/", "_").replace("\\", "_").replace("..", "_")


def _scratchpad_paths(transcript_id: str) -> tuple[str, str] | None:
    """Return workspace-relative (json_path, md_path), or None when unavailable.

    None means there is no bound session workspace (e.g. a background/CLI run),
    in which case scratchpad staging is unavailable and callers must degrade.
    Paths are relative to the workspace root; the shared workspace file tools
    resolve and confine them.
    """
    if not current_session_workspace():
        return None
    tid = _safe_transcript_id(transcript_id)
    return (
        os.path.join(_SCRATCHPAD_DIR, tid, "issues.json"),
        os.path.join(_SCRATCHPAD_DIR, tid, "issues.md"),
    )


def _issue_preview_row(issue: dict[str, Any]) -> dict[str, Any]:
    """Compact per-issue preview safe to return to the model (no big fields)."""
    src = issue.get("source") or {}
    return {
        "bug_name": issue.get("bug_name", ""),
        "priority": issue.get("priority", ""),
        "status": issue.get("status", ""),
        "message_ts": (src.get("message_ts") or "") if isinstance(src, dict) else "",
        "gh_issue_number": issue.get("gh_issue_number"),
    }


def build_preview(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the compact preview list for a set of issue dicts."""
    return [_issue_preview_row(issue) for issue in issues]


def _render_markdown(
    transcript_id: str,
    issues: list[dict[str, Any]],
    progress: dict[str, Any],
    failures: list[dict[str, Any]],
) -> str:
    """Render a human-readable scratchpad for browsing in the workspace."""
    lines = [
        f"# Bughunt extracted issues ({len(issues)})",
        f"transcript_id: {transcript_id}",
        "",
        "## Progress",
        f"- chunks: {progress.get('chunks_processed', 0)}/{progress.get('chunks_total', 0)}",
        f"- bugs found: {progress.get('bugs_found', len(issues))}",
        f"- bugs filed: {progress.get('bugs_filed', 0)}",
        f"- skipped duplicates: {progress.get('skipped_duplicates', 0)}",
        f"- flagged related: {progress.get('flagged_related', 0)}",
        f"- chunks failed: {len(progress.get('chunks_failed') or [])}",
        "",
    ]
    for i, issue in enumerate(issues, start=1):
        src = issue.get("source") or {}
        link = src.get("permalink") or src.get("deep_link") or ""
        lines.append(
            f"## {i}. [{issue.get('priority', '?')}] {issue.get('bug_name', '')}"
        )
        lines.append(
            f"- status: {issue.get('status', '')} · "
            f"domain: {issue.get('bug_domain', '')} · "
            f"confidence: {issue.get('confidence', '')}"
        )
        if link:
            lines.append(f"- source: {link}")
        if issue.get("gh_issue_number"):
            lines.append(f"- GitHub: #{issue['gh_issue_number']}")
        elif issue.get("filing_status"):
            lines.append(f"- filing: {issue['filing_status']}")
        desc = (issue.get("description") or "").strip()
        if desc:
            lines.append(f"- {desc}")
        lines.append("")
    if failures:
        lines.extend(["## Failures", ""])
        for failure in failures:
            lines.append(
                f"- chunk {failure.get('chunk_index', '?')}: "
                f"{failure.get('error', 'unknown_error')}"
            )
        lines.append("")
    return "\n".join(lines)


def _write_scratchpad_payload(
    transcript_id: str, payload: dict[str, Any], markdown: str
) -> dict[str, Any]:
    """Write JSON + best-effort Markdown scratchpad payload."""
    paths = _scratchpad_paths(transcript_id)
    if paths is None:
        logger.warning("bughunt_scratchpad_no_workspace", transcript_id=transcript_id)
        return {
            "staged": False,
            "issue_count": len(payload.get("issues") or []),
            "error": "no_session_workspace",
        }

    json_path, md_path = paths
    write_result = write_workspace_file(
        json_path, json.dumps(payload, ensure_ascii=False)
    )
    if "error" in write_result:
        logger.warning(
            "bughunt_scratchpad_write_failed",
            transcript_id=transcript_id,
            error=write_result["error"],
        )
        return {
            "staged": False,
            "issue_count": len(payload.get("issues") or []),
            "error": write_result["error"],
        }

    md_result = write_workspace_file(md_path, markdown)
    if "error" in md_result:
        logger.info(
            "bughunt_scratchpad_md_write_failed",
            transcript_id=transcript_id,
            error=md_result["error"],
        )

    return {
        "staged": True,
        "path": write_result.get("path", json_path),
        "issue_count": len(payload.get("issues") or []),
    }


def stage_issues(
    transcript_id: str,
    issues: list[dict[str, Any]],
    *,
    progress: dict[str, Any] | None = None,
    failures: list[dict[str, Any]] | None = None,
    partial: bool = False,
) -> dict[str, Any]:
    """Write current extraction-and-filing working memory to the scratchpad.

    Returns a structured result: ``{"staged": bool, "path": str, "issue_count":
    int, "error"?: str}``. The scratchpad file is the source of truth, so a
    failed write means nothing was staged and the caller must surface it.
    """
    transcript_id = (transcript_id or "").strip()
    if not transcript_id:
        raise ValueError("transcript_id is required.")

    # Compact (single-line) JSON: the reader is line-paginated, so keeping the
    # payload on one line means one read returns the whole document (bounded by
    # the generous byte cap, not the line cap).
    progress = dict(progress or {})
    failures = list(failures or [])
    payload = {
        "transcript_id": transcript_id,
        "issues": issues,
        "partial": bool(partial),
        "chunk_failures": failures,
        "progress": progress,
    }
    write_result = _write_scratchpad_payload(
        transcript_id,
        payload,
        _render_markdown(transcript_id, issues, progress, failures),
    )
    if write_result.get("staged"):
        logger.info(
            "bughunt_scratchpad_staged",
            transcript_id=transcript_id,
            issue_count=len(issues),
            path=write_result.get("path"),
        )
    return write_result


def stage_extraction_failure(
    transcript_id: str,
    failures: list[dict[str, Any]],
    *,
    partial_issue_count: int = 0,
) -> dict[str, Any]:
    """Write a failed-run marker while preserving inspectable working memory."""
    transcript_id = (transcript_id or "").strip()
    if not transcript_id:
        raise ValueError("transcript_id is required.")

    write_result = stage_issues(
        transcript_id,
        [],
        progress={
            "bugs_found": partial_issue_count,
            "chunks_failed": [
                failure.get("chunk_index")
                for failure in failures
                if failure.get("chunk_index") is not None
            ],
        },
        failures=failures,
        partial=True,
    )
    if write_result.get("staged"):
        logger.warning(
            "bughunt_scratchpad_partial_marker_written",
            transcript_id=transcript_id,
            failure_count=len(failures),
            partial_issue_count=partial_issue_count,
            path=write_result.get("path"),
        )
    return write_result


def load_staged_issues(transcript_id: str) -> StagedIssues:
    """Load staged issues from the workspace scratchpad file.

    Returns a :class:`StagedIssues` with ``found=False`` and a ``reason`` when
    the scratchpad is missing/unreachable — never raises for the "not staged"
    case, so callers can return a clean signal instead of a tool error.
    """
    transcript_id = (transcript_id or "").strip()
    if not transcript_id:
        return StagedIssues(found=False, issues=[], reason="missing_transcript_id")

    paths = _scratchpad_paths(transcript_id)
    if paths is None:
        return StagedIssues(found=False, issues=[], reason="no_session_workspace")

    json_path, _ = paths
    # Read the whole scratchpad (single JSON doc): request all lines.
    read_result = read_workspace_file(json_path, offset=0, limit=10_000_000)
    if "error" in read_result:
        return StagedIssues(found=False, issues=[], reason="scratchpad_not_found")

    content = read_result.get("content")
    if not content:
        return StagedIssues(found=False, issues=[], reason="scratchpad_empty")

    try:
        data = json.loads(content)
        issues = data.get("issues") if isinstance(data, dict) else None
        if not isinstance(issues, list):
            return StagedIssues(found=False, issues=[], reason="scratchpad_malformed")
    except json.JSONDecodeError:
        return StagedIssues(found=False, issues=[], reason="scratchpad_malformed")

    failures = data.get("chunk_failures")
    progress = data.get("progress")
    return StagedIssues(
        found=True,
        issues=issues,
        partial=data.get("partial") is True,
        failures=failures if isinstance(failures, list) else [],
        progress=progress if isinstance(progress, dict) else {},
    )


def load_staged_issue_models(transcript_id: str) -> list[Issue]:
    """Load staged issues as validated ``Issue`` models (empty if none staged)."""
    staged = load_staged_issues(transcript_id)
    if not staged.found:
        return []
    return [Issue.model_validate(issue) for issue in staged.issues]
