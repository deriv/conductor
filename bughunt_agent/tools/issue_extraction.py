"""Chunked bughunt extraction with inline GitHub-first filing."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from google.adk.tools import ToolContext
from google.adk.tools.agent_tool import AgentTool
from pydantic import ValidationError

from src.config.settings import settings
from src.logging import get_logger
from src.tools.executor_client import run_sync

from ..agents.issue_extraction_agent import (
    FINISH_REASON_STATE_KEY,
    build_issue_extraction_agent,
    issue_extraction_agent,
)
from ..schemas.issue import Issue, IssueList
from ..store import get_bughunt_store
from .gh_filing import (
    ExistingIssueIndex,
    TitleIndexEntry,
    check_duplicate,
    file_bug_to_github,
    load_existing_issues,
    title_tokens,
)
from .issue_scratchpad import build_preview, stage_extraction_failure, stage_issues
from .transcript_chunker import (
    TranscriptUnit,
    chunk_result_summary,
    chunk_transcript,
    parse_transcript_units,
)

logger = get_logger(__name__)

_RETRY_HINT_MARKER = "<<CORRECTION>>"
_TRUNCATED_REASONS = {"length", "max_tokens", "max_token", "finishreason.max_tokens"}


class ExtractorTruncatedError(RuntimeError):
    """Raised before parsing when the child model exhausts its output budget."""


def _truncate_error(exc: BaseException, *, max_chars: int = 600) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= max_chars else f"{text[: max_chars - 1]}…"


@lru_cache(maxsize=2)
def _issue_extractor_tool(max_tokens_multiplier: float = 1.0) -> AgentTool:
    """Build cached base/boosted AgentTool wrappers."""
    if max_tokens_multiplier == 1.0:
        agent = issue_extraction_agent
    else:
        agent = build_issue_extraction_agent(
            max_tokens=max(1, int(128_000 * max_tokens_multiplier))
        )
    return AgentTool(agent=agent)


def _channel_header_from_row(row: dict[str, Any], explicit: str) -> str:
    explicit = (explicit or "").strip()
    if explicit:
        return explicit
    name = (
        row.get("slack_channel_name") or row.get("channel_name") or "unknown"
    ).strip()
    channel_id = (row.get("slack_channel_id") or row.get("channel_id") or "").strip()
    return f"Channel: #{name} ({channel_id})"


def _normalise_extractor_result(result: Any) -> list[dict[str, Any]]:
    if result is None:
        return []
    if isinstance(result, IssueList):
        return [issue.model_dump(mode="json") for issue in result.issues]
    if isinstance(result, list):
        return [item for item in result if isinstance(item, dict)]
    if isinstance(result, dict) and isinstance(result.get("issues"), list):
        return [
            item.model_dump(mode="json") if isinstance(item, Issue) else item
            for item in result["issues"]
            if isinstance(item, Issue | dict)
        ]
    logger.warning(
        "bughunt_extractor_unexpected_result", result_type=type(result).__name__
    )
    return []


def _header_from_chunk(stored_header: str, fallback: str) -> str:
    for line in stored_header.splitlines():
        stripped = line.strip()
        if stripped.startswith("Channel:"):
            return stripped
        if stripped.startswith("# channel:"):
            return "Channel:" + stripped.removeprefix("# channel:")
    return fallback


def _request_for_units(header: str, units: list[TranscriptUnit]) -> str:
    return f"{header}\n\n" + "\n\n".join(unit.text for unit in units)


def _retry_hint_from_error(exc: BaseException, *, max_chars: int = 600) -> str:
    error = _truncate_error(exc, max_chars=max_chars)
    return (
        f"\n\n{_RETRY_HINT_MARKER}\n"
        "Your previous response could not be parsed into the required schema.\n"
        f"Validation error:\n{error}\n"
        "Return ONLY a JSON object matching the schema: "
        '{"issues": [<Issue>, ...]}. '
        "Do NOT wrap it in Markdown code fences or add prose. Preserve the "
        "`source` object exactly as copied from the transcript."
    )


def _request_with_retry_hint(request: str, exc: BaseException) -> str:
    base = request.split(_RETRY_HINT_MARKER, 1)[0].rstrip()
    return f"{base}{_retry_hint_from_error(exc)}"


def _tool_state(tool_context: ToolContext) -> Any:
    return getattr(tool_context, "state", None)


def _clear_finish_reason(tool_context: ToolContext) -> None:
    """Clear the extractor finish-reason flag from tool state.

    ADK ``ToolContext.state`` may not implement ``__delitem__`` (only get/set),
    so prefer ``pop`` and treat missing delete support as a no-op.
    """
    state = _tool_state(tool_context)
    if state is None:
        return
    try:
        pop = getattr(state, "pop", None)
        if callable(pop):
            pop(FINISH_REASON_STATE_KEY, None)
            return
        del state[FINISH_REASON_STATE_KEY]
    except (KeyError, TypeError, AttributeError, NotImplementedError):
        pass


def _finish_reason(tool_context: ToolContext) -> str:
    state = _tool_state(tool_context)
    if state is None:
        return ""
    try:
        return str(state.get(FINISH_REASON_STATE_KEY) or "").strip().lower()
    except AttributeError:
        return ""


def _is_truncated(tool_context: ToolContext) -> bool:
    reason = _finish_reason(tool_context)
    return reason in _TRUNCATED_REASONS or reason.endswith(".max_tokens")


def _run_extractor_once(
    *,
    tool: AgentTool,
    request: str,
    tool_context: ToolContext,
) -> list[dict[str, Any]]:
    """Run once, rejecting truncated output before accepting parsed data."""
    _clear_finish_reason(tool_context)
    try:
        result = run_sync(
            tool.run_async(args={"request": request}, tool_context=tool_context)
        )
    except Exception as exc:
        if _is_truncated(tool_context):
            raise ExtractorTruncatedError("extractor output was truncated") from exc
        raise
    if _is_truncated(tool_context):
        raise ExtractorTruncatedError("extractor output was truncated")
    return _normalise_extractor_result(result)


def _extract_request_with_retries(
    *,
    tool: AgentTool,
    request: str,
    tool_context: ToolContext,
    chunk_index: int,
    unit_index: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, list[dict[str, Any]]]:
    """Run extraction with a boosted truncation retry and one feedback retry."""
    retry_count = max(
        0, int(getattr(settings, "BUGHUNT_EXTRACT_CHUNK_RETRIES", 1) or 0)
    )
    recovered: list[dict[str, Any]] = []
    attempt_request = request
    attempt_tool = tool
    boosted = False
    validation_retries = 0

    while True:
        try:
            issues = _run_extractor_once(
                tool=attempt_tool,
                request=attempt_request,
                tool_context=tool_context,
            )
            if boosted:
                recovered.append(
                    {
                        "chunk_index": chunk_index,
                        "unit_index": unit_index,
                        "recovery": "higher_output_budget",
                    }
                )
            elif validation_retries:
                recovered.append(
                    {
                        "chunk_index": chunk_index,
                        "unit_index": unit_index,
                        "recovery": "retry_with_feedback",
                    }
                )
            return issues, None, recovered
        except ExtractorTruncatedError as exc:
            if not boosted:
                boosted = True
                attempt_tool = _issue_extractor_tool(1.5)
                logger.warning(
                    "bughunt_chunk_truncated_retrying_higher_budget",
                    chunk_index=chunk_index,
                    unit_index=unit_index,
                )
                continue
            failure = {
                "chunk_index": chunk_index,
                "error": _truncate_error(exc),
                "truncated": True,
            }
            if unit_index is not None:
                failure["unit_index"] = unit_index
            return [], failure, recovered
        except Exception as exc:  # noqa: BLE001 - bounded schema retry
            if validation_retries < retry_count:
                validation_retries += 1
                attempt_request = _request_with_retry_hint(attempt_request, exc)
                continue
            failure = {
                "chunk_index": chunk_index,
                "error": _truncate_error(exc),
                "truncated": False,
            }
            if unit_index is not None:
                failure["unit_index"] = unit_index
            return [], failure, recovered


def _extract_truncated_chunk_by_halves(
    *,
    chunk: str,
    tool_context: ToolContext,
    chunk_index: int,
    channel_header: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Retry a twice-truncated chunk as two thread-contiguous halves."""
    stored_header, units, _ = parse_transcript_units(chunk)
    if len(units) <= 1:
        return (
            [],
            [
                {
                    "chunk_index": chunk_index,
                    "error": "truncated_chunk_could_not_be_split",
                    "truncated": True,
                }
            ],
            [],
        )

    midpoint = max(1, len(units) // 2)
    halves = [units[:midpoint], units[midpoint:]]
    header = _header_from_chunk(stored_header, channel_header)
    candidates: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    recovered: list[dict[str, Any]] = [
        {
            "chunk_index": chunk_index,
            "recovery": "split_chunk_in_half",
            "half_count": 2,
        }
    ]
    for half_index, half in enumerate(halves, start=1):
        issues, failure, half_recovered = _extract_request_with_retries(
            tool=_issue_extractor_tool(),
            request=_request_for_units(header, half),
            tool_context=tool_context,
            chunk_index=chunk_index,
            unit_index=half_index,
        )
        candidates.extend(issues)
        recovered.extend(half_recovered)
        if failure is not None:
            failures.append(failure)
    return candidates, failures, recovered


def _progress(
    *,
    chunks_total: int,
    chunks_processed: int,
    issues: list[dict[str, Any]],
    filed_count: int,
    skipped_duplicates: int,
    skipped_title_duplicates: int,
    flagged_related: int,
    failures: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "chunks_total": chunks_total,
        "chunks_processed": chunks_processed,
        "bugs_found": len(issues),
        "bugs_filed": filed_count,
        "skipped_duplicates": skipped_duplicates,
        "skipped_title_duplicates": skipped_title_duplicates,
        "flagged_related": flagged_related,
        "chunks_failed": sorted(
            {
                failure["chunk_index"]
                for failure in failures
                if failure.get("chunk_index") is not None
            }
        ),
    }


def _record_new_open_issue(
    index: ExistingIssueIndex, issue: Issue, issue_number: int
) -> None:
    index.message_ts_to_issue[issue.source.message_ts] = issue_number
    index.open_titles.append(
        TitleIndexEntry(
            number=issue_number,
            title=issue.bug_name,
            tokens=title_tokens(issue.bug_name),
        )
    )


def extract_bughunt_issues(
    transcript_id: str, tool_context: ToolContext, channel_header: str = ""
) -> dict[str, Any]:
    """Extract, validate, deduplicate, and file bugs directly to GitHub."""
    transcript_id = (transcript_id or "").strip()
    if not transcript_id:
        raise ValueError("transcript_id is required.")

    row = get_bughunt_store().get_transcript(transcript_id)
    if row is None:
        return {"error": "not_found", "transcript_id": transcript_id}

    transcript_text = (row.get("transcript_text") or "").strip()
    if not transcript_text:
        from .slack_dump import render_messages_transcript  # noqa: PLC0415

        transcript_text, _count = render_messages_transcript(
            row["slack_channel_id"],
            channel_name=row.get("slack_channel_name") or row["slack_channel_id"],
            days=int(row.get("lookback_days") or 0),
            oldest_ts=row.get("window_oldest_ts"),
            latest_ts=row.get("window_latest_ts"),
        )
        transcript_text = (transcript_text or "").strip()
    if not transcript_text:
        return {
            "error": "empty_transcript",
            "transcript_id": transcript_id,
            "issue_count": 0,
            "filed_count": 0,
            "partial": False,
        }

    header = _channel_header_from_row(row, channel_header)
    channel_name = row.get("slack_channel_name") or "unknown"
    chunk_result = chunk_transcript(
        transcript_text,
        channel_header=header,
        chunk_token_budget=settings.BUGHUNT_EXTRACT_CHUNK_TOKENS,
    )

    try:
        github_index = load_existing_issues(settings.BUGHUNT_ISSUE_REPO)
    except Exception as exc:  # noqa: BLE001 - fail closed against duplicate filing
        failure = [
            {
                "chunk_index": None,
                "error": f"gh_index_unavailable: {_truncate_error(exc)}",
            }
        ]
        stage_extraction_failure(transcript_id, failure)
        return {
            "error": "gh_index_unavailable",
            "detail": _truncate_error(exc),
            "transcript_id": transcript_id,
            "issue_count": 0,
            "filed_count": 0,
            "partial": True,
        }

    issues_for_scratchpad: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    recovered_failures: list[dict[str, Any]] = []
    validation_errors: list[dict[str, Any]] = []
    filing_failures: list[dict[str, Any]] = []
    seen_message_ts: set[str] = set()
    candidate_count = 0
    filed_count = 0
    skipped_duplicates = 0
    skipped_title_duplicates = 0
    flagged_related = 0
    gh_issue_numbers: list[int] = []
    stage_result: dict[str, Any] = {"staged": False}
    tool = _issue_extractor_tool()

    for chunk_index, chunk in enumerate(chunk_result.chunks, start=1):
        chunk_candidates, failure, recovered = _extract_request_with_retries(
            tool=tool,
            request=chunk,
            tool_context=tool_context,
            chunk_index=chunk_index,
        )
        recovered_failures.extend(recovered)
        if failure is not None and failure.get("truncated"):
            (
                chunk_candidates,
                split_failures,
                split_recovered,
            ) = _extract_truncated_chunk_by_halves(
                chunk=chunk,
                tool_context=tool_context,
                chunk_index=chunk_index,
                channel_header=header,
            )
            failures.extend(split_failures)
            recovered_failures.extend(split_recovered)
        elif failure is not None:
            failures.append(failure)

        candidate_count += len(chunk_candidates)
        for candidate_index, candidate in enumerate(chunk_candidates):
            try:
                issue = Issue.model_validate(candidate)
            except ValidationError as exc:
                validation_errors.append(
                    {
                        "chunk_index": chunk_index,
                        "candidate_index": candidate_index,
                        "error": _truncate_error(exc),
                    }
                )
                continue

            message_ts = issue.source.message_ts
            if not message_ts or not chunk_result.index.has_message(message_ts):
                validation_errors.append(
                    {
                        "chunk_index": chunk_index,
                        "candidate_index": candidate_index,
                        "error": "source.message_ts_not_in_transcript",
                        "message_ts": message_ts,
                    }
                )
                continue
            if message_ts in seen_message_ts:
                continue
            seen_message_ts.add(message_ts)

            issue_row = issue.model_dump(mode="json")
            duplicate = check_duplicate(
                issue,
                github_index,
                related_threshold=settings.BUGHUNT_DEDUP_TITLE_RELATED_THRESHOLD,
                skip_threshold=settings.BUGHUNT_DEDUP_TITLE_SKIP_THRESHOLD,
            )
            if duplicate.should_skip:
                skipped_duplicates += 1
                if duplicate.title_duplicate is not None:
                    skipped_title_duplicates += 1
                    issue_row.update(
                        {
                            "filing_status": "title_duplicate",
                            "gh_issue_number": duplicate.title_duplicate[0],
                            "duplicate_title": duplicate.title_duplicate[1],
                        }
                    )
                else:
                    issue_row.update(
                        {
                            "filing_status": "already_filed",
                            "gh_issue_number": duplicate.existing_issue_number,
                        }
                    )
                issues_for_scratchpad.append(issue_row)
                continue

            if duplicate.related_issue is not None:
                flagged_related += 1
                issue_row["related_issue_number"] = duplicate.related_issue[0]

            filing = file_bug_to_github(
                issue,
                channel_name,
                settings.BUGHUNT_ISSUE_REPO,
                duplicate.related_issue,
            )
            if filing.get("filed"):
                number = filing.get("issue_number")
                if isinstance(number, int):
                    gh_issue_numbers.append(number)
                    _record_new_open_issue(github_index, issue, number)
                filed_count += 1
                issue_row.update(
                    {
                        "filing_status": "filed",
                        "gh_issue_number": number,
                        "gh_issue_url": filing.get("html_url"),
                    }
                )
            else:
                issue_row["filing_status"] = "failed"
                filing_failures.append(
                    {
                        "chunk_index": chunk_index,
                        "message_ts": message_ts,
                        "bug_name": issue.bug_name,
                        "error": filing.get("error", "github_issue_creation_failed"),
                    }
                )
            issues_for_scratchpad.append(issue_row)

        all_failures = [*failures, *validation_errors, *filing_failures]
        stage_result = stage_issues(
            transcript_id,
            issues_for_scratchpad,
            progress=_progress(
                chunks_total=len(chunk_result.chunks),
                chunks_processed=chunk_index,
                issues=issues_for_scratchpad,
                filed_count=filed_count,
                skipped_duplicates=skipped_duplicates,
                skipped_title_duplicates=skipped_title_duplicates,
                flagged_related=flagged_related,
                failures=all_failures,
            ),
            failures=all_failures,
            partial=bool(all_failures),
        )

    summary = chunk_result_summary(chunk_result)
    all_failures = [*failures, *validation_errors, *filing_failures]
    result: dict[str, Any] = {
        "transcript_id": transcript_id,
        "channel_id": row.get("slack_channel_id"),
        "channel_name": channel_name,
        "chunk_count": summary["chunk_count"],
        "unit_count": summary["unit_count"],
        "candidate_count": candidate_count,
        "issue_count": len(issues_for_scratchpad),
        "filed_count": filed_count,
        "skipped_duplicates": skipped_duplicates,
        "skipped_title_duplicates": skipped_title_duplicates,
        "flagged_related": flagged_related,
        "gh_issue_numbers": gh_issue_numbers,
        "preview": build_preview(issues_for_scratchpad),
        "staged": bool(stage_result.get("staged")),
        "partial": bool(all_failures),
        "chunk_failures": failures,
        "recovered_chunk_failures": recovered_failures,
        "validation_errors": validation_errors,
        "filing_failures": filing_failures,
    }
    if not stage_result.get("staged"):
        result["staging_error"] = stage_result.get("error", "scratchpad_write_failed")
    return result
