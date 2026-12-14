"""Deterministic chunking for stored bughunt transcripts.

The parent bughunt agent must never relay a large transcript through an LLM tool
argument.  This module loads the already-stored transcript text and splits it in
code into raw, thread-contiguous chunks that are small enough for the structured
issue extractor to read faithfully.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from src.logging import get_logger

logger = get_logger(__name__)

# Top-level dump lines start with an ISO-8601 timestamp. Thread replies are
# indented and begin with "↳ {<timestamp> ...}". Continuation lines (image notes,
# reactions, wrapped text) are neither and remain attached to the current unit.
_TOP_LEVEL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\s+")
_REPLY_RE = re.compile(r"^\s*↳ \{\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\s+")
_MSG_RE = re.compile(r"\[msg:([^\]]+)\]")
_THREAD_RE = re.compile(r"\[thread:([^\]]+)\]")


@dataclass(frozen=True)
class TranscriptUnit:
    """One indivisible extraction unit: a top-level message and its replies."""

    text: str
    message_ts: str | None = None
    thread_ts: str | None = None
    token_count: int = 0


@dataclass
class TranscriptIndex:
    """Lookup table used by reconciliation to ground extracted issues."""

    message_lines: dict[str, str] = field(default_factory=dict)
    message_to_thread: dict[str, str] = field(default_factory=dict)
    thread_lines: dict[str, list[str]] = field(
        default_factory=lambda: defaultdict(list)
    )
    ordered_lines: list[str] = field(default_factory=list)

    def has_message(self, message_ts: str | None) -> bool:
        return bool(message_ts and message_ts in self.message_lines)

    def has_thread(self, thread_ts: str | None) -> bool:
        return bool(thread_ts and thread_ts in self.thread_lines)

    def tail_for_thread(
        self, thread_ts: str | None, *, max_lines: int = 12
    ) -> list[str]:
        if not thread_ts:
            return []
        return self.thread_lines.get(thread_ts, [])[-max_lines:]

    def nearby_lines_after(
        self, message_ts: str | None, *, max_lines: int = 12
    ) -> list[str]:
        """Return a small ordered window after an unthreaded source message."""
        if not message_ts:
            return []
        marker = f"[msg:{message_ts}]"
        for idx, line in enumerate(self.ordered_lines):
            if marker in line:
                return self.ordered_lines[idx + 1 : idx + 1 + max_lines]
        return []


@dataclass(frozen=True)
class ChunkResult:
    """Return value from :func:`chunk_transcript`."""

    chunks: list[str]
    index: TranscriptIndex
    units: list[TranscriptUnit]


def _count_tokens(text: str) -> int:
    """Count tokens with project utility, falling back to chars/4 estimation."""
    try:
        from src.callbacks.context_manager import count_tokens  # noqa: PLC0415

        return count_tokens(text)
    except Exception:  # noqa: BLE001 - token counting must never break extraction
        try:
            from src.browser.context_overflow import estimate_tokens  # noqa: PLC0415

            return estimate_tokens(text)
        except Exception:  # noqa: BLE001
            return max(1, len(text) // 4)


def _extract_ts(line: str) -> tuple[str | None, str | None]:
    msg = _MSG_RE.search(line)
    thread = _THREAD_RE.search(line)
    message_ts = msg.group(1).strip() if msg else None
    thread_ts = thread.group(1).strip() if thread else None
    return message_ts, thread_ts


def _is_header_line(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith("#") or stripped.startswith("Channel:")


def _split_header_and_body(transcript_text: str) -> tuple[str, list[str]]:
    """Return (header_text, body_lines) from a stored transcript.

    Stored transcript text may be wrapped by spotlight envelopes in tool output;
    the actual Supabase row is plain text.  This parser is intentionally tolerant:
    it treats leading comment/header lines as header until the first timestamped
    message line, then all remaining lines are body.
    """
    lines = transcript_text.splitlines()
    header: list[str] = []
    body_start = 0
    for i, line in enumerate(lines):
        if _TOP_LEVEL_RE.match(line) or _REPLY_RE.match(line):
            body_start = i
            break
        if _is_header_line(line):
            header.append(line)
            continue
        # Unknown leading line: keep it in the header rather than dropping it.
        header.append(line)
    else:
        body_start = len(lines)

    return "\n".join(header).strip(), lines[body_start:]


def _build_channel_header(
    *, explicit_channel_header: str | None, stored_header: str
) -> str:
    explicit = (explicit_channel_header or "").strip()
    if explicit:
        return explicit

    for line in stored_header.splitlines():
        stripped = line.strip()
        if stripped.startswith("Channel:"):
            return stripped
        if stripped.startswith("# channel:"):
            # Convert dump header format "# channel: #name (CID)" to extractor
            # format "Channel: #name (CID)".
            return "Channel:" + stripped.removeprefix("# channel:")
    return "Channel: #unknown ()"


def _record_line(
    index: TranscriptIndex, line: str, current_thread: str | None
) -> str | None:
    """Record message/thread metadata from one raw dump line.

    Returns the effective thread id after processing the line.
    """
    message_ts, thread_ts = _extract_ts(line)
    effective_thread = thread_ts or current_thread or message_ts

    if line.strip():
        index.ordered_lines.append(line)
    if message_ts:
        index.message_lines[message_ts] = line
        if effective_thread:
            index.message_to_thread[message_ts] = effective_thread
    if effective_thread and (message_ts or line.strip()):
        index.thread_lines[effective_thread].append(line)
    return effective_thread


def parse_transcript_units(
    transcript_text: str,
) -> tuple[str, list[TranscriptUnit], TranscriptIndex]:
    """Parse a transcript into thread-contiguous units and an evidence index."""
    stored_header, body_lines = _split_header_and_body(transcript_text)
    units: list[TranscriptUnit] = []
    index = TranscriptIndex()
    current_lines: list[str] = []
    current_message_ts: str | None = None
    current_thread_ts: str | None = None
    active_thread_ts: str | None = None

    def flush() -> None:
        nonlocal current_lines, current_message_ts, current_thread_ts
        if not current_lines:
            return
        text = "\n".join(current_lines).strip("\n")
        if text:
            units.append(
                TranscriptUnit(
                    text=text,
                    message_ts=current_message_ts,
                    thread_ts=current_thread_ts or current_message_ts,
                    token_count=_count_tokens(text),
                )
            )
        current_lines = []
        current_message_ts = None
        current_thread_ts = None

    for line in body_lines:
        is_top = bool(_TOP_LEVEL_RE.match(line))
        is_reply = bool(_REPLY_RE.match(line))

        if is_top:
            flush()
            current_lines = [line]
            msg_ts, thread_ts = _extract_ts(line)
            current_message_ts = msg_ts
            current_thread_ts = thread_ts or msg_ts
            active_thread_ts = _record_line(index, line, current_thread_ts)
            continue

        if not current_lines and not is_reply:
            # Leading non-message junk after the header; ignore rather than
            # creating a fake unit.
            continue

        current_lines.append(line)
        active_thread_ts = _record_line(index, line, active_thread_ts)

    flush()
    return stored_header, units, index


def chunk_transcript(
    transcript_text: str,
    *,
    channel_header: str | None = None,
    chunk_token_budget: int = 8_000,
) -> ChunkResult:
    """Split a bughunt transcript into raw, thread-contiguous chunks.

    Args:
        transcript_text: Full stored transcript text (not the truncated preview).
        channel_header: Extractor header, e.g. ``"Channel: #bugs (C123)"``.
        chunk_token_budget: Target maximum tokens per chunk. A single oversized
            thread is emitted whole, as its own chunk.

    """
    if not transcript_text or not transcript_text.strip():
        return ChunkResult(chunks=[], index=TranscriptIndex(), units=[])

    budget = max(1, int(chunk_token_budget or 8_000))
    stored_header, units, index = parse_transcript_units(transcript_text)
    header = _build_channel_header(
        explicit_channel_header=channel_header, stored_header=stored_header
    )
    header_tokens = _count_tokens(header) + 2

    chunks: list[str] = []
    current: list[TranscriptUnit] = []
    current_tokens = header_tokens

    def flush() -> None:
        nonlocal current, current_tokens
        if not current:
            return
        chunk_body = "\n\n".join(unit.text for unit in current)
        chunks.append(f"{header}\n\n{chunk_body}".strip())
        current = []
        current_tokens = header_tokens

    for unit in units:
        unit_tokens = max(1, unit.token_count)
        would_exceed = current and current_tokens + unit_tokens > budget
        if would_exceed:
            flush()
        current.append(unit)
        current_tokens += unit_tokens
        if unit_tokens + header_tokens > budget:
            # Oversized indivisible thread: emit it whole immediately so it
            # does not drag following short threads into the large chunk.
            flush()

    flush()
    logger.info(
        "bughunt_transcript_chunked",
        chunk_count=len(chunks),
        unit_count=len(units),
        chunk_token_budget=budget,
    )
    return ChunkResult(chunks=chunks, index=index, units=units)


def chunk_result_summary(result: ChunkResult) -> dict[str, Any]:
    """Small serialisable summary for logging/tests."""
    return {
        "chunk_count": len(result.chunks),
        "unit_count": len(result.units),
        "message_count": len(result.index.message_lines),
        "thread_count": len(result.index.thread_lines),
    }
