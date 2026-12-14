"""Unified staged-file reader for large files uploaded via Slack.

Large files uploaded by Slack users are staged in Supabase Storage by the Slack
bot.  This tool downloads the file to a local ADK-server cache (once per object
path, subsequent calls hit the cache) and exposes it to the agent as paged
batches with a token budget.

File type is auto-detected from the object_path extension:
- ``*.csv``  → CSV mode: parses with DictReader, always returns headers + rows
- everything else → text mode: reads raw lines, returns joined content

Pass ``file_type="csv"`` or ``file_type="text"`` to override auto-detection when
the filename extension does not match the actual content (e.g. a CSV exported
as ``report.txt``).
"""

import csv
import io
from pathlib import Path
from typing import Any

import tiktoken

from src.config.settings import settings
from src.logging import get_logger
from src.tools.file_system_common import is_sensitive_path
from src.tools.staged_object_cache import (  # noqa: F401 — re-export for csv_reader / tests
    _cache_path_for,
    _ensure_cached,
    _validate_object_path,
)

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Public tool
# ---------------------------------------------------------------------------


def read_staged_file(
    object_path: str,
    start_line: int = 1,
    max_lines: int = 200,
    file_type: str = "",
) -> dict[str, Any]:
    """Read a batch of lines/rows from a large file staged in Supabase Storage.

    The file is downloaded from the private ``slack-uploads`` Supabase Storage
    bucket and cached locally on the ADK server.  Subsequent calls with the
    same ``object_path`` read from the local cache — Supabase is only contacted
    **once per file per pod restart**.

    **File type detection:**
    - ``*.csv`` object paths are parsed as CSV (structured rows + headers)
    - All other extensions are read as plain text (raw lines)
    - Pass ``file_type="csv"`` or ``file_type="text"`` to override

    **CSV mode** — ``headers`` and ``rows`` are populated; ``content`` is empty::

        batch = read_staged_file(object_path, start_line=1, max_lines=200)
        while batch.get("next_start_line") is not None:
            batch = read_staged_file(object_path, start_line=batch["next_start_line"])
        # batch["headers"]  → column names, always present on every call
        # batch["rows"]     → list of dicts keyed by column name

    **Text mode** — ``content`` is populated; ``headers`` and ``rows`` are empty::

        chunk = read_staged_file(object_path, start_line=1, max_lines=500)
        while chunk.get("next_start_line") is not None:
            chunk = read_staged_file(object_path, start_line=chunk["next_start_line"])
        # chunk["content"]  → raw text of this chunk

    Args:
        object_path: Supabase Storage object key shown in the
                     ``[Large File: ...]`` context part injected into the
                     conversation.
        start_line:  1-indexed position to start reading from.  For CSV,
                     line 1 is the first data row (header is excluded from
                     the count).  Pass 1 for the first batch.
        max_lines:   Maximum lines (text) or rows (CSV) per batch.
                     Capped at ``settings.MAX_LINES_LIMIT``.
        file_type:   ``""`` (auto-detect from extension), ``"csv"``, or
                     ``"text"``.

    Returns:
        A dict with the following fields — all always present:

        - ``object_path`` (str)
        - ``file_type`` (str): ``"csv"`` or ``"text"``
        - ``content`` (str): raw text chunk (text mode); ``""`` for CSV
        - ``headers`` (list[str]): column names (CSV); ``[]`` for text
        - ``rows`` (list[dict]): row dicts (CSV); ``[]`` for text
        - ``total_lines`` (int): total data rows (CSV) or total lines (text)
        - ``read_start_line`` (int)
        - ``lines_read`` (int)
        - ``next_start_line`` (int | None): ``None`` when file exhausted
        - ``is_truncated`` (bool)
        - ``truncation_reason`` (str | None): ``"max_lines"`` or ``"token_limit"``
        - ``token_count`` (int)
        - ``error`` (str | None)

    """
    # --- input validation ---------------------------------------------------

    path_error = _validate_object_path(object_path)
    if path_error:
        return _error_response(object_path, path_error)

    if start_line is None or start_line < 1:
        start_line = 1

    max_lines_limit: int = settings.MAX_LINES_LIMIT
    if max_lines is None or max_lines <= 0:
        max_lines = max_lines_limit
    elif max_lines > max_lines_limit:
        logger.warning(
            "staged_file_max_lines_capped",
            requested=max_lines,
            cap=max_lines_limit,
        )
        max_lines = max_lines_limit

    max_token_length: int = settings.MAX_TOKEN_LENGTH

    # --- resolve file type --------------------------------------------------

    resolved_file_type = (file_type or "").strip().lower()
    if resolved_file_type not in ("csv", "text"):
        # Auto-detect by the last segment of the object_path.
        basename = object_path.strip().split("/")[-1]
        resolved_file_type = "csv" if basename.lower().endswith(".csv") else "text"

    # --- ensure file is cached locally -------------------------------------

    try:
        cache_file = _ensure_cached(object_path)
    except RuntimeError as exc:
        return _error_response(object_path, str(exc))

    if is_sensitive_path(str(cache_file)):
        return _error_response(object_path, "Access denied: sensitive cache path.")

    # --- tokeniser ---------------------------------------------------------

    try:
        enc = tiktoken.get_encoding("cl100k_base")
    except Exception as exc:
        return _error_response(object_path, f"Failed to load tokeniser: {exc}")

    # --- dispatch to CSV or text reader ------------------------------------

    if resolved_file_type == "csv":
        return _read_csv(
            object_path=object_path,
            cache_file=cache_file,
            start_line=start_line,
            max_lines=max_lines,
            max_token_length=max_token_length,
            enc=enc,
        )
    return _read_text(
        object_path=object_path,
        cache_file=cache_file,
        start_line=start_line,
        max_lines=max_lines,
        max_token_length=max_token_length,
        enc=enc,
    )


# ---------------------------------------------------------------------------
# CSV reader
# ---------------------------------------------------------------------------


def _read_csv(
    *,
    object_path: str,
    cache_file: Path,
    start_line: int,
    max_lines: int,
    max_token_length: int,
    enc: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """Read a batch of rows from a cached CSV file."""
    try:
        raw_bytes = cache_file.read_bytes()
        text = raw_bytes.decode("utf-8", errors="replace")
    except Exception as exc:
        return _error_response(object_path, f"Failed to read cache file: {exc}")

    try:
        reader = csv.DictReader(io.StringIO(text))
        headers: list[str] = list(reader.fieldnames or [])
        all_rows: list[dict[str, str]] = list(reader)
    except Exception as exc:
        return _error_response(object_path, f"Failed to parse CSV: {exc}")

    total_lines = len(all_rows)

    # start_line is 1-indexed; row index = start_line - 1
    start_index = start_line - 1

    batch_rows: list[dict[str, str]] = []
    token_count = 0
    is_truncated = False
    truncation_reason: str | None = None

    for i, row in enumerate(all_rows):
        if i < start_index:
            continue

        if len(batch_rows) >= max_lines:
            is_truncated = True
            truncation_reason = "max_lines"
            break

        row_text = ",".join(str(v) for v in row.values()) + "\n"
        try:
            row_tokens = len(enc.encode(row_text))
        except Exception:
            row_tokens = len(row_text) // 4

        if token_count + row_tokens > max_token_length:
            is_truncated = True
            truncation_reason = "token_limit"
            break

        batch_rows.append(dict(row))
        token_count += row_tokens

    lines_read = len(batch_rows)
    actual_end = start_line + lines_read - 1
    next_start_line: int | None = actual_end + 1 if actual_end < total_lines else None

    logger.info(
        "staged_file_csv_batch_read",
        object_path=object_path,
        start_line=start_line,
        lines_read=lines_read,
        total_lines=total_lines,
        token_count=token_count,
        is_truncated=is_truncated,
    )

    return {
        "object_path": object_path,
        "file_type": "csv",
        "content": "",
        "headers": headers,
        "rows": batch_rows,
        "total_lines": total_lines,
        "read_start_line": start_line,
        "lines_read": lines_read,
        "next_start_line": next_start_line,
        "is_truncated": is_truncated,
        "truncation_reason": truncation_reason,
        "token_count": token_count,
        "error": None,
    }


# ---------------------------------------------------------------------------
# Text reader
# ---------------------------------------------------------------------------


def _read_text(
    *,
    object_path: str,
    cache_file: Path,
    start_line: int,
    max_lines: int,
    max_token_length: int,
    enc: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """Read a chunk of lines from a cached plain-text file."""
    start_index = start_line - 1  # convert 1-indexed to 0-indexed

    content_lines: list[str] = []
    total_lines = 0
    lines_read = 0
    token_count = 0
    hit_max_limit = False
    hit_token_limit = False

    try:
        with cache_file.open(encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                total_lines += 1

                if i < start_index:
                    continue

                if lines_read >= max_lines:
                    if not hit_max_limit:
                        logger.debug(
                            "staged_file_text_hit_max_lines",
                            max_lines=max_lines,
                            object_path=object_path,
                        )
                        hit_max_limit = True
                    continue

                try:
                    line_tokens = len(enc.encode(line))
                except Exception:
                    line_tokens = len(line) // 4

                if token_count + line_tokens > max_token_length:
                    if not hit_token_limit:
                        logger.debug(
                            "staged_file_text_hit_token_limit",
                            max_token_length=max_token_length,
                            object_path=object_path,
                        )
                        hit_token_limit = True
                    continue

                content_lines.append(line)
                lines_read += 1
                token_count += line_tokens

    except Exception as exc:
        return _error_response(object_path, f"Failed to read cache file: {exc}")

    is_truncated = (
        hit_max_limit or hit_token_limit or (start_index + lines_read < total_lines)
    )
    truncation_reason: str | None = None
    if hit_token_limit:
        truncation_reason = "token_limit"
    elif hit_max_limit:
        truncation_reason = "max_lines"

    actual_end_line = start_line + lines_read - 1
    next_start_line: int | None = (
        actual_end_line + 1 if actual_end_line < total_lines else None
    )

    logger.info(
        "staged_file_text_chunk_read",
        object_path=object_path,
        start_line=start_line,
        lines_read=lines_read,
        total_lines=total_lines,
        token_count=token_count,
        is_truncated=is_truncated,
    )

    return {
        "object_path": object_path,
        "file_type": "text",
        "content": "".join(content_lines),
        "headers": [],
        "rows": [],
        "total_lines": total_lines,
        "read_start_line": start_line,
        "lines_read": lines_read,
        "next_start_line": next_start_line,
        "is_truncated": is_truncated,
        "truncation_reason": truncation_reason,
        "token_count": token_count,
        "error": None,
    }


# ---------------------------------------------------------------------------
# Error helper
# ---------------------------------------------------------------------------


def _error_response(object_path: str, error: str) -> dict[str, Any]:
    logger.error("staged_file_error", object_path=object_path, error=error)
    return {
        "object_path": object_path,
        "file_type": "",
        "content": "",
        "headers": [],
        "rows": [],
        "total_lines": 0,
        "read_start_line": 1,
        "lines_read": 0,
        "next_start_line": None,
        "is_truncated": False,
        "truncation_reason": None,
        "token_count": 0,  # nosec B105: token count
        "error": error,
    }
