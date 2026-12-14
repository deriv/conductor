"""Read-only bughunt storage tools exposed to the root agent."""

from __future__ import annotations

import re
from typing import Any

from src.config.settings import settings
from src.utils.spotlight import wrap_untrusted

from ..store import get_bughunt_store
from .issue_scratchpad import load_staged_issues
from .slack_dump import _extract_channel_id
from .transcript_chunker import chunk_transcript

_SENDER_MENTION_RE = re.compile(r"<@([A-Z0-9]+)(?:\|[^>]+)?>")


def _norm_owner_name(name: str | None) -> str:
    return (name or "").strip().lstrip("@").strip().lower()


def _build_name_to_slack_id(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Best-effort legacy owner-name to Slack-id mapping for archived tasks."""
    name_to_id: dict[str, str] = {}
    for row in rows:
        raw = row.get("raw_issue") or {}
        slack_id = raw.get("assignee_slack_id")
        if slack_id:
            for key in ("assigned_to", "suggested_assignee"):
                name = _norm_owner_name(raw.get(key) or row.get(key))
                if name:
                    name_to_id.setdefault(name, slack_id)
        sender = (row.get("source") or {}).get("sender") or ""
        match = _SENDER_MENTION_RE.search(sender)
        if match:
            name = _norm_owner_name(sender.split("(")[0])
            if name:
                name_to_id.setdefault(name, match.group(1))
    return name_to_id


def _resolve_channel_id(channel: str) -> str:
    resolved = channel
    if not resolved:
        try:
            from slack_orchestrator.callbacks import (  # noqa: PLC0415
                get_channel_id_from_context,
            )

            resolved = get_channel_id_from_context() or ""
        except ImportError:
            pass
    if not resolved:
        raise ValueError(
            "No channel specified and none could be auto-resolved from the current "
            "Slack session. Pass a channel id or URL explicitly."
        )
    return _extract_channel_id(resolved)


def get_bughunt_transcript(transcript_id: str, chunk_index: int = 0) -> dict[str, Any]:
    """Read one page of a stored bughunt transcript by id.

    Large transcripts (100k+ tokens) are split into thread-contiguous pages by
    the same chunker used for extraction, so a single call never returns more
    than ``BUGHUNT_TRANSCRIPT_READ_CHUNK_TOKENS`` tokens — otherwise the
    before-tool callback would reject the whole result as too long and the
    caller would get nothing back at all. Pass ``chunk_index=0,1,2,...`` while
    ``is_truncated`` is true to read subsequent pages.
    """
    transcript_id = (transcript_id or "").strip()
    if not transcript_id:
        raise ValueError("transcript_id is required.")

    row = get_bughunt_store().get_transcript(transcript_id)
    if row is None:
        return {"error": "not_found", "transcript_id": transcript_id}

    transcript_text = row.get("transcript_text")
    if transcript_text is None:
        from .slack_dump import render_messages_transcript  # noqa: PLC0415

        transcript_text, message_count = render_messages_transcript(
            row["slack_channel_id"],
            channel_name=row.get("slack_channel_name") or row["slack_channel_id"],
            days=int(row.get("lookback_days") or 0),
            oldest_ts=row.get("window_oldest_ts"),
            latest_ts=row.get("window_latest_ts"),
        )
    else:
        message_count = row["message_count"]

    chunk_result = chunk_transcript(
        transcript_text or "",
        chunk_token_budget=settings.BUGHUNT_TRANSCRIPT_READ_CHUNK_TOKENS,
    )
    # Unparseable/legacy text (no dump-format lines) yields no chunker units;
    # fall back to the raw text as a single page rather than dropping it.
    pages = chunk_result.chunks or [transcript_text or ""]
    total_pages = len(pages)
    page_index = max(0, min(int(chunk_index or 0), total_pages - 1))

    return {
        "transcript_id": row["id"],
        "channel_id": row["slack_channel_id"],
        "channel_name": row["slack_channel_name"],
        "message_count": message_count,
        "created_at": row.get("created_at"),
        "chunk_index": page_index,
        "chunk_count": total_pages,
        "is_truncated": page_index + 1 < total_pages,
        "transcript_text": wrap_untrusted(
            pages[page_index], source="bughunt_transcript"
        ),
    }


def read_bughunt_issues(
    transcript_id: str, offset: int = 0, limit: int = 10
) -> dict[str, Any]:
    """Read one bounded page from extraction working memory."""
    transcript_id = (transcript_id or "").strip()
    if not transcript_id:
        raise ValueError("transcript_id is required.")

    staged = load_staged_issues(transcript_id)
    if not staged.found:
        return {
            "transcript_id": transcript_id,
            "total": 0,
            "issues": [],
            "status": "not_staged",
            "reason": staged.reason,
            "detail": (
                "No extracted issues for this transcript. Run "
                "extract_bughunt_issues for this transcript_id first."
            ),
        }

    try:
        start = max(0, int(offset))
    except (TypeError, ValueError):
        start = 0
    try:
        page = max(1, int(limit))
    except (TypeError, ValueError):
        page = 10

    return {
        "transcript_id": transcript_id,
        "total": len(staged.issues),
        "offset": start,
        "limit": page,
        "partial": staged.partial,
        "progress": staged.progress,
        "issues": staged.issues[start : start + page],
    }


def list_bughunt_tasks(
    channel: str = "", status: str | None = None, all_channels: bool = False
) -> dict[str, Any]:
    """List archived Supabase bughunt tasks, newest first."""
    channel_id = None if all_channels else _resolve_channel_id(channel)
    rows = get_bughunt_store().list_tasks(channel_id, status=status)
    name_to_id = _build_name_to_slack_id(rows)

    def resolve_slack_id(row: dict[str, Any]) -> str | None:
        stored = (row.get("raw_issue") or {}).get("assignee_slack_id")
        if stored:
            return stored
        for key in ("assigned_to", "suggested_assignee"):
            name = _norm_owner_name(row.get(key))
            if name and name in name_to_id:
                return name_to_id[name]
        return None

    return {
        "channel_id": channel_id,
        "task_count": len(rows),
        "tasks": [
            {
                "task_id": row["id"],
                "channel_id": row.get("channel_id") or channel_id,
                "bug_name": row["bug_name"],
                "bug_domain": row["bug_domain"],
                "category": row["category"],
                "description": row["description"],
                "status": row["status"],
                "confidence": row["confidence"],
                "priority": row["priority"],
                "assigned_to": row.get("assigned_to"),
                "assignee_slack_id": resolve_slack_id(row),
                "suggested_assignee": row.get("suggested_assignee"),
                "suggestion_reasoning": row.get("suggestion_reasoning"),
                "labels": row.get("labels") or [],
                "source_permalink": (row.get("source") or {}).get("permalink") or "",
                "source_deep_link": (row.get("source") or {}).get("deep_link") or "",
                "github_issue_url": row.get("github_issue_url"),
                "created_at": row.get("created_at"),
                "updated_at": row.get("updated_at"),
            }
            for row in rows
        ],
    }
