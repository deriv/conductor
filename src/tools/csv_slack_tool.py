"""Tool for posting a file (with a preview) to a Slack thread.

This is the reverse-direction complement to the large-file ingestion pipeline:
while ``read_staged_file`` lets an agent consume a large user-uploaded file,
this tool lets an agent share a result file back to the user in Slack.

The full file is uploaded via ``files_upload_v2`` (same pattern as
``pdf_report_tool.py``).  A summary ``initial_comment`` is posted with the
file.  For CSV files a native Slack Block Kit ``table`` block is posted as a
second ``chat.postMessage`` call immediately after the upload so the user can
see the column structure rendered in Slack's own table UI:

- **CSV files** — rendered as a native Slack table block via ``chat.postMessage``.
- **Other text files** — first lines rendered as a fenced code block.
- **Binary files** (PDF, images, Office documents, archives, etc.) — uploaded
  as-is with no text preview; the comment shows the file size in bytes.
"""

import csv
import io
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from src.config.settings import settings
from src.logging import get_logger
from src.tools.executor_client import call_executor_file_op
from src.tools.file_system_common import (
    executor_path_info,
    is_path_within_allowed_dirs,
    is_sensitive_path,
)
from src.utils.ephemeral_tooling_paths import resolve_executor_hosted_path

logger = get_logger(__name__)

# Maximum preview lines posted as an initial comment.
_DEFAULT_PREVIEW_LINES = 10
_MAX_PREVIEW_LINES = 50

# Slack table blocks look best when columns are kept manageable.
_MAX_PREVIEW_COLUMNS = 10
# Maximum characters displayed per table cell before truncation.
_MAX_CELL_VALUE_LENGTH = 200

# Minimum columns required for content sniffing to classify text as CSV.
_CSV_SNIFF_MIN_COLUMNS = 2
# Number of rows sampled when sniffing for CSV structure.
_CSV_SNIFF_SAMPLE_ROWS = 8

# Extensions that should be treated as binary (no UTF-8 text preview).
_BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".ico",
        ".webp",
        ".tiff",
        ".tif",
        ".xlsx",
        ".xls",
        ".docx",
        ".doc",
        ".pptx",
        ".ppt",
        ".zip",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".parquet",
        ".feather",
        ".arrow",
        ".pb",
        ".pkl",
        ".pickle",
        ".npy",
        ".npz",
        ".mp4",
        ".mp3",
        ".wav",
        ".avi",
        ".mov",
    }
)


def _is_path_allowed(path: str) -> bool:
    """Return True when *path* resolves within the allowed directories or /tmp."""
    return is_path_within_allowed_dirs(
        path,
        list(settings.allowed_paths_list),
        allow_system_temp=True,
    )


def _load_file_bytes(path: str) -> tuple[bytes | None, str | None]:
    """Load file bytes from the code-executor workspace or the local disk.

    Returns ``(data, error)``.  Executor-hosted paths (session workspace or
    ``/tmp`` remapped into it) are fetched via the executor ``/files/read``
    API so conductor can upload files the agent wrote with ``write_file``.
    """
    session_name, executor_path = resolve_executor_hosted_path(path)
    if session_name is not None:
        info = executor_path_info(path)
        if info is not None and info.get("is_dir"):
            return None, f"Path is not a file: {path}"
        suffix = Path(path).suffix.lower()
        if suffix in _BINARY_EXTENSIONS:
            # Executor /files/read is UTF-8 text-only today.
            return None, (
                f"Binary file on code-executor cannot be uploaded yet ({path}). "
                "Copy it to a path readable on conductor, or upload a text/CSV file."
            )
        result = call_executor_file_op(
            "read",
            {"session_name": session_name, "path": executor_path},
        )
        if "error" in result:
            return None, str(result["error"])
        content = result.get("content")
        if content is None:
            return None, f"File not found: {path}"
        return str(content).encode("utf-8"), None

    resolved = Path(executor_path).resolve()
    if not resolved.exists():
        return None, f"File not found: {path}"
    if not resolved.is_file():
        return None, f"Path is not a file: {path}"
    try:
        return resolved.read_bytes(), None
    except OSError as exc:
        return None, f"Failed to read file: {exc}"


def _build_slack_table_block(
    headers: list[str], rows: list[list[str]]
) -> dict[str, Any] | None:
    """Build a Slack Block Kit ``table`` block from *headers* and *rows*.

    Truncates to ``_MAX_PREVIEW_COLUMNS`` columns (within Slack's 20-cell
    per-row limit).  Header cells use bold ``rich_text``; data cells use
    ``raw_text``.  Returns ``None`` when *headers* is empty.
    """
    if not headers:
        return None

    cols = headers[:_MAX_PREVIEW_COLUMNS]

    def _bold_cell(text: str) -> dict[str, Any]:
        return {
            "type": "rich_text",
            "elements": [
                {
                    "type": "rich_text_section",
                    "elements": [
                        {
                            "type": "text",
                            "text": str(text)[:_MAX_CELL_VALUE_LENGTH],
                            "style": {"bold": True},
                        }
                    ],
                }
            ],
        }

    def _raw_cell(text: str) -> dict[str, Any]:
        return {"type": "raw_text", "text": str(text)[:_MAX_CELL_VALUE_LENGTH]}

    header_row = [_bold_cell(h) for h in cols]
    data_rows = [
        [_raw_cell(row[i] if i < len(row) else "") for i in range(len(cols))]
        for row in rows
    ]

    return {
        "type": "table",
        "column_settings": [{"is_wrapped": False} for _ in cols],
        "rows": [header_row] + data_rows,
    }


def _post_csv_preview_message(  # noqa: PLR0913
    *,
    client: "WebClient",
    channel: str,
    thread_ts: str,
    display_name: str,
    headers: list[str],
    rows: list[list[str]],
    total_lines: int,
) -> None:
    """Post the CSV table preview as a Block Kit ``table`` via ``chat.postMessage``.

    Called after a successful ``files_upload_v2``.  Failures are logged as
    warnings only — the file is already uploaded so we must not surface an
    error to the caller.
    """
    table_block = _build_slack_table_block(headers, rows)
    if table_block is None:
        return

    blocks: list[dict[str, Any]] = [table_block]

    if len(headers) > _MAX_PREVIEW_COLUMNS:
        shown = min(len(headers), _MAX_PREVIEW_COLUMNS)
        blocks.append(
            {
                "type": "rich_text",
                "elements": [
                    {
                        "type": "rich_text_section",
                        "elements": [
                            {
                                "type": "text",
                                "text": f"showing {shown} of {len(headers)} columns",
                                "style": {"italic": True},
                            }
                        ],
                    }
                ],
            }
        )

    msg_kwargs: dict[str, Any] = {
        "channel": channel,
        "blocks": blocks,
        "text": f"{display_name} — {total_lines:,} rows preview",
    }
    if thread_ts:
        msg_kwargs["thread_ts"] = thread_ts

    try:
        client.chat_postMessage(**msg_kwargs)
    except SlackApiError as exc:
        error_msg = exc.response.get("error", str(exc))
        logger.warning(
            "file_slack_tool.csv_preview.slack_error",
            display_name=display_name,
            error=error_msg,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "file_slack_tool.csv_preview.error",
            display_name=display_name,
            error=str(exc),
        )


def _looks_like_csv(text: str) -> bool:
    """Return True when *text* appears to be CSV data.

    Heuristic: the first ``_CSV_SNIFF_SAMPLE_ROWS`` rows are parseable by
    ``csv.reader``, all have the same number of columns, and that column count
    is at least ``_CSV_SNIFF_MIN_COLUMNS``.  Single-column content, empty
    content, and content that fails parsing are not classified as CSV.

    Used as a fallback when the filename does not carry a ``.csv`` extension
    so that agents that pass ``filename="results"`` or ``filename="report.txt"``
    still get a native Slack table preview when the content is tabular.
    """
    try:
        reader = csv.reader(io.StringIO(text))
        rows = [row for row, _ in zip(reader, range(_CSV_SNIFF_SAMPLE_ROWS + 1))]
    except Exception:
        return False

    if len(rows) < 2:
        return False

    col_count = len(rows[0])
    if col_count < _CSV_SNIFF_MIN_COLUMNS:
        return False

    return all(len(row) == col_count for row in rows[1:])


def _post_content_to_slack(
    *,
    content: str,
    filename: str,
    title: str,
    preview_lines: int,
    resolved_channel: str,
    resolved_thread_ts: str,
) -> dict[str, Any]:
    """Inline-content path: write *content* to a temp file, upload, then delete.

    The temp file is always removed in the ``finally`` block — success or
    failure — so no leftover files accumulate on the ADK server's filesystem.
    """
    safe_filename_arg = (filename or "").strip()
    if not safe_filename_arg:
        return _error_result("", "filename must be provided when using content mode.")

    ext_lower = Path(safe_filename_arg).suffix.lower()
    # Primary detection: explicit .csv extension.
    # Fallback: sniff the content so agents that pass filename="results" or
    # filename="report.txt" still get a Markdown table when the data is tabular.
    is_csv = ext_lower == ".csv" or (ext_lower != ".csv" and _looks_like_csv(content))
    file_type = "csv" if is_csv else "text"

    original_ext = Path(safe_filename_arg).suffix
    # When content sniffing promoted the file to CSV, ensure the Slack filename
    # and the temp-file suffix both use .csv so Slack recognises the file type.
    if is_csv and not original_ext:
        original_ext = ".csv"
    suffix = original_ext or ".txt"

    display_name = title.strip() or safe_filename_arg
    safe_fn = re.sub(r"[^\w.\-]", "_", display_name)
    # Preserve original extension when title is used as the display name — without
    # it Slack can't determine the file type (e.g. PDFs lose the .pdf icon).
    if original_ext and not Path(safe_fn).suffix:
        safe_fn += original_ext

    preview_lines = max(
        1, min(preview_lines or _DEFAULT_PREVIEW_LINES, _MAX_PREVIEW_LINES)
    )

    # Build preview from the in-memory content (no disk read needed).
    total_lines: int
    preview_lines_shown: int
    initial_comment: str
    csv_headers: list[str] = []
    csv_preview_data: list[list[str]] = []

    if is_csv:
        try:
            reader = csv.reader(io.StringIO(content))
            all_rows = list(reader)
        except Exception as exc:
            return _error_result(
                safe_filename_arg, f"Failed to parse CSV content: {exc}"
            )

        csv_headers = all_rows[0] if all_rows else []
        data_rows = all_rows[1:] if len(all_rows) > 1 else []
        total_lines = len(data_rows)
        csv_preview_data = data_rows[:preview_lines]
        preview_lines_shown = len(csv_preview_data)
        initial_comment = (
            f"*{display_name}* — {total_lines:,} rows, {len(csv_headers)} columns"
        )
    else:
        raw_lines = content.splitlines()
        total_lines = len(raw_lines)
        preview_content = raw_lines[:preview_lines]
        preview_lines_shown = len(preview_content)
        preview_block = "\n".join(preview_content)
        initial_comment = (
            f"*{display_name}* — {total_lines:,} lines\n\n```\n{preview_block}\n```"
        )

    bot_token: str = settings.SLACK_BOT_TOKEN
    if not bot_token:
        return _error_result(safe_filename_arg, "SLACK_BOT_TOKEN is not configured.")

    tmp_path: str | None = None
    try:
        client = WebClient(token=bot_token)
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=suffix, delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write(content)
            tmp_path = tmp.name

        upload_kwargs: dict[str, Any] = {
            "channel": resolved_channel,
            "file": tmp_path,
            "filename": safe_fn,
            "title": display_name,
            "initial_comment": initial_comment,
        }
        if resolved_thread_ts:
            upload_kwargs["thread_ts"] = resolved_thread_ts

        client.files_upload_v2(**upload_kwargs)
        logger.info(
            "file_slack_tool.content_upload.success",
            filename=safe_fn,
            file_type=file_type,
            channel=resolved_channel,
            thread_ts=resolved_thread_ts,
            total_lines=total_lines,
        )

        if is_csv and csv_headers:
            _post_csv_preview_message(
                client=client,
                channel=resolved_channel,
                thread_ts=resolved_thread_ts,
                display_name=display_name,
                headers=csv_headers,
                rows=csv_preview_data,
                total_lines=total_lines,
            )

        return {
            "success": True,
            "file_path": "",
            "filename": safe_fn,
            "file_type": file_type,
            "total_lines": total_lines,
            "preview_lines_shown": preview_lines_shown,
            "channel": resolved_channel,
            "thread_ts": resolved_thread_ts or None,
            "error": None,
        }

    except SlackApiError as exc:
        error_msg = exc.response.get("error", str(exc))
        logger.error(
            "file_slack_tool.content_upload.slack_error",
            filename=safe_fn,
            error=error_msg,
        )
        return _error_result(safe_filename_arg, f"Slack upload failed: {error_msg}")

    except Exception as exc:  # noqa: BLE001
        logger.error(
            "file_slack_tool.content_upload.error", filename=safe_fn, error=str(exc)
        )
        return _error_result(safe_filename_arg, f"Upload failed: {exc}")

    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _inline_content_too_large(content: str) -> str | None:
    """Return an error message when *content* exceeds inline limits, else None."""
    max_chars = settings.POST_FILE_TO_SLACK_MAX_INLINE_CHARS
    max_lines = settings.POST_FILE_TO_SLACK_MAX_INLINE_LINES
    n_chars = len(content)
    n_lines = len(content.splitlines())
    if n_chars <= max_chars and n_lines <= max_lines:
        return None
    return (
        f"Inline content too large ({n_chars:,} chars / {n_lines:,} lines; "
        f"limits are {max_chars:,} chars / {max_lines:,} lines). "
        "Do NOT retry with content=. "
        'Call write_file(file_path="/tmp/<name>.csv", content=...) '
        "(or edit_file for small fixes) then "
        'post_file_to_slack(file_path="/tmp/<name>.csv").'
    )


def post_file_to_slack(
    file_path: str = "",
    title: str = "",
    preview_lines: int = _DEFAULT_PREVIEW_LINES,
    channel: str = "",
    thread_ts: str = "",
    content: str = "",
    filename: str = "",
) -> dict[str, Any]:
    """Upload a file to the current Slack thread with a content preview.

    Supports two modes — choose one:

    **Inline mode** (small text/CSV only):
        Pass ``content`` and ``filename`` when the payload is under
        ``settings.POST_FILE_TO_SLACK_MAX_INLINE_CHARS`` characters and
        ``settings.POST_FILE_TO_SLACK_MAX_INLINE_LINES`` lines.  Larger
        payloads are rejected — write them with ``write_file`` under ``/tmp``
        and use file mode.

    **File mode** (preferred for large results / any binary):
        Pass ``file_path`` (absolute path to an existing file).

    Uploads the full file via ``files_upload_v2`` and posts a preview in the
    ``initial_comment``:

    - **CSV files** — first *preview_lines* data rows posted as a native Slack
      ``table`` block so the user can see the column structure immediately.
    - **Other text files** — first *preview_lines* raw lines in a fenced code
      block.
    - **Binary files** (PDF, images, Office documents, archives, etc.) —
      uploaded as-is; the ``initial_comment`` shows the file name and size in
      bytes.  No text preview is attempted.  Binary files **must** use file
      mode (``file_path``); the ``content`` parameter is text-only.

    Args:
        file_path:     Absolute path to the file on the ADK server.  Required
                       in file mode; leave empty when using ``content``.
                       Supports any file type including binary.
        title:         Display title for the Slack file upload.  Defaults to
                       the filename.
        preview_lines: Number of lines/rows to include in the preview (1–50).
                       Defaults to 10.  Ignored for binary files.
        channel:       Slack channel ID.  If empty, resolved from the current
                       session context.
        thread_ts:     Slack thread timestamp.  If empty, resolved from the
                       current session context.
        content:       Raw text content of the file (inline mode).  When set,
                       ``file_path`` is ignored and a temp file is created,
                       uploaded, then deleted automatically.  Text-only —
                       binary content must use ``file_path`` instead.
                       Rejected when over the inline size limits.
        filename:      Filename to use in Slack (e.g. ``"report.csv"``).
                       Required when ``content`` is provided; ignored in file
                       mode (the basename of ``file_path`` is used instead).

    Returns:
        A dict with the following fields:

        - ``success`` (bool)
        - ``file_path`` (str)
        - ``filename`` (str)
        - ``file_type`` (str): ``"csv"``, ``"text"``, or ``"binary"``
        - ``total_lines`` (int): data rows (CSV), total lines (text), or
          ``0`` for binary files.
        - ``preview_lines_shown`` (int)
        - ``channel`` (str)
        - ``thread_ts`` (str | None)
        - ``error`` (str | None): set when the call fails.

    """
    from slack_orchestrator.callbacks import (  # noqa: PLC0415
        get_channel_id_from_context,
        get_thread_id_from_context,
    )

    resolved_channel = (channel or "").strip() or get_channel_id_from_context() or ""
    resolved_thread_ts = (thread_ts or "").strip() or get_thread_id_from_context() or ""

    if not resolved_channel:
        return _error_result(
            file_path or filename,
            "Error: could not determine the Slack channel. "
            "Ensure the agent is running inside a Slack thread context.",
        )

    # --- inline-content mode -----------------------------------------------
    # When `content` is provided the caller does not need to write a file first.
    # We create a temp file, upload it, and delete it — the disk is always clean.

    if (content or "").strip():
        oversized = _inline_content_too_large(content)
        if oversized is not None:
            return _error_result(filename or file_path, oversized)
        return _post_content_to_slack(
            content=content,
            filename=filename,
            title=title,
            preview_lines=preview_lines,
            resolved_channel=resolved_channel,
            resolved_thread_ts=resolved_thread_ts,
        )

    # --- file mode: path validation ----------------------------------------

    if not file_path or not file_path.strip():
        return _error_result(
            file_path,
            "Either file_path or content must be provided.",
        )

    normalized = file_path.strip()

    if is_sensitive_path(normalized):
        return _error_result(normalized, "Access denied: sensitive file path.")

    if not _is_path_allowed(normalized):
        return _error_result(
            normalized,
            "Access denied: file_path is outside the allowed directories.",
        )

    data, load_error = _load_file_bytes(normalized)
    if load_error is not None or data is None:
        return _error_result(normalized, load_error or f"File not found: {normalized}")

    path_name = Path(normalized).name
    suffix_lower = Path(normalized).suffix.lower()
    is_binary = suffix_lower in _BINARY_EXTENSIONS
    # Primary detection: explicit .csv extension.
    # Fallback for text files with no .csv extension: sniff the first few lines.
    if not is_binary and suffix_lower != ".csv":
        try:
            sample = "\n".join(
                data.decode("utf-8", errors="replace").splitlines()[
                    : _CSV_SNIFF_SAMPLE_ROWS + 1
                ]
            )
            is_csv = _looks_like_csv(sample)
        except Exception:
            is_csv = False
    else:
        is_csv = not is_binary and suffix_lower == ".csv"
    file_type = "binary" if is_binary else ("csv" if is_csv else "text")

    display_name = title.strip() or path_name
    safe_filename = re.sub(r"[^\w.\-]", "_", display_name)
    # When content sniffing promoted the file to CSV but the file has no extension,
    # add .csv so Slack shows the correct file type icon.
    effective_ext = Path(normalized).suffix or (".csv" if is_csv else "")
    if effective_ext and not Path(safe_filename).suffix:
        safe_filename += effective_ext

    # --- build preview and gather stats ------------------------------------

    preview_lines = max(
        1, min(preview_lines or _DEFAULT_PREVIEW_LINES, _MAX_PREVIEW_LINES)
    )

    total_lines: int
    preview_lines_shown: int
    initial_comment: str
    csv_headers: list[str] = []
    csv_preview_data: list[list[str]] = []

    if is_binary:
        file_size = len(data)
        total_lines = 0
        preview_lines_shown = 0
        initial_comment = f"*{display_name}* — binary file ({file_size:,} bytes)"
    elif is_csv:
        try:
            text = data.decode("utf-8", errors="replace")
            reader = csv.reader(io.StringIO(text))
            all_rows = list(reader)
        except Exception as exc:
            return _error_result(normalized, f"Failed to read CSV: {exc}")

        csv_headers = all_rows[0] if all_rows else []
        data_rows = all_rows[1:] if len(all_rows) > 1 else []
        total_lines = len(data_rows)

        csv_preview_data = data_rows[:preview_lines]
        preview_lines_shown = len(csv_preview_data)

        initial_comment = (
            f"*{display_name}* — {total_lines:,} rows, {len(csv_headers)} columns"
        )
    else:
        try:
            raw_lines = data.decode("utf-8", errors="replace").splitlines()
        except Exception as exc:
            return _error_result(normalized, f"Failed to read file: {exc}")

        total_lines = len(raw_lines)
        preview_content = raw_lines[:preview_lines]
        preview_lines_shown = len(preview_content)

        preview_block = "\n".join(preview_content)
        initial_comment = (
            f"*{display_name}* — {total_lines:,} lines\n\n```\n{preview_block}\n```"
        )

    # --- upload to Slack ---------------------------------------------------

    bot_token: str = settings.SLACK_BOT_TOKEN
    if not bot_token:
        return _error_result(normalized, "SLACK_BOT_TOKEN is not configured.")

    tmp_path: str | None = None
    suffix = effective_ext or ".txt"

    try:
        client = WebClient(token=bot_token)
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name

        upload_kwargs: dict[str, Any] = {
            "channel": resolved_channel,
            "file": tmp_path,
            "filename": safe_filename,
            "title": display_name,
            "initial_comment": initial_comment,
        }
        if resolved_thread_ts:
            upload_kwargs["thread_ts"] = resolved_thread_ts

        client.files_upload_v2(**upload_kwargs)
        logger.info(
            "file_slack_tool.upload.success",
            filename=safe_filename,
            file_type=file_type,
            channel=resolved_channel,
            thread_ts=resolved_thread_ts,
            total_lines=total_lines,
            file_size_bytes=len(data) if is_binary else None,
        )

        if is_csv and csv_headers:
            _post_csv_preview_message(
                client=client,
                channel=resolved_channel,
                thread_ts=resolved_thread_ts,
                display_name=display_name,
                headers=csv_headers,
                rows=csv_preview_data,
                total_lines=total_lines,
            )

        return {
            "success": True,
            "file_path": normalized,
            "filename": safe_filename,
            "file_type": file_type,
            "total_lines": total_lines,
            "preview_lines_shown": preview_lines_shown,
            "channel": resolved_channel,
            "thread_ts": resolved_thread_ts or None,
            "error": None,
        }

    except SlackApiError as exc:
        error_msg = exc.response.get("error", str(exc))
        logger.error(
            "file_slack_tool.upload.slack_error",
            filename=safe_filename,
            error=error_msg,
        )
        return _error_result(normalized, f"Slack upload failed: {error_msg}")

    except Exception as exc:  # noqa: BLE001
        logger.error(
            "file_slack_tool.upload.error", filename=safe_filename, error=str(exc)
        )
        return _error_result(normalized, f"Upload failed: {exc}")

    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def post_csv_to_slack(
    file_path: str,
    title: str = "",
    preview_rows: int = _DEFAULT_PREVIEW_LINES,
    channel: str = "",
    thread_ts: str = "",
) -> dict[str, Any]:
    """Backward-compatible alias for :func:`post_file_to_slack`.

    Prefer ``post_file_to_slack`` for new agents — it handles any file type.
    """
    result = post_file_to_slack(
        file_path=file_path,
        title=title,
        preview_lines=preview_rows,
        channel=channel,
        thread_ts=thread_ts,
    )
    # Translate unified response fields back to the old shape for callers that
    # inspect ``total_rows`` / ``preview_rows_shown`` directly.
    if "total_lines" in result:
        result["total_rows"] = result["total_lines"]
    if "preview_lines_shown" in result:
        result["preview_rows_shown"] = result["preview_lines_shown"]
    return result


def _error_result(file_path: str, error: str) -> dict[str, Any]:
    logger.error("file_slack_tool.error", file_path=file_path, error=error)
    return {
        "success": False,
        "file_path": file_path,
        "filename": "",
        "file_type": "",
        "total_lines": 0,
        "preview_lines_shown": 0,
        "channel": "",
        "thread_ts": None,
        "error": error,
    }
