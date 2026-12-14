"""Tests for post_file_to_slack — binary, CSV, and text file handling."""

import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.tools.csv_slack_tool import (
    _BINARY_EXTENSIONS,
    _build_slack_table_block,
    _looks_like_csv,
    post_file_to_slack,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_FAKE_CHANNEL = "C12345678"
_FAKE_THREAD = "1700000000.000001"


def _mock_context(channel: str = _FAKE_CHANNEL, thread: str = _FAKE_THREAD):
    """Patch Slack context helpers to return fixed channel/thread."""
    return patch.multiple(
        "src.tools.csv_slack_tool",
        **{},  # no direct patches here — use side_effect below
    )


def _slack_context_patches(channel: str = _FAKE_CHANNEL, thread: str = _FAKE_THREAD):
    return [
        patch(
            "slack_orchestrator.callbacks.get_channel_id_from_context",
            return_value=channel,
        ),
        patch(
            "slack_orchestrator.callbacks.get_thread_id_from_context",
            return_value=thread,
        ),
    ]


def _apply_patches(patches):
    for p in patches:
        p.start()
    return patches


def _stop_patches(patches) -> None:
    for p in patches:
        p.stop()


# ---------------------------------------------------------------------------
# _BINARY_EXTENSIONS sanity checks
# ---------------------------------------------------------------------------


def test_binary_extensions_are_lowercase_with_dot() -> None:
    for ext in _BINARY_EXTENSIONS:
        assert ext.startswith("."), f"Extension should start with '.': {ext!r}"
        assert ext == ext.lower(), f"Extension should be lowercase: {ext!r}"


def test_binary_extensions_includes_common_types() -> None:
    expected = {".pdf", ".png", ".jpg", ".xlsx", ".zip", ".parquet", ".mp4"}
    assert expected.issubset(_BINARY_EXTENSIONS)


def test_csv_not_in_binary_extensions() -> None:
    assert ".csv" not in _BINARY_EXTENSIONS


def test_txt_not_in_binary_extensions() -> None:
    assert ".txt" not in _BINARY_EXTENSIONS


# ---------------------------------------------------------------------------
# Missing channel — error result
# ---------------------------------------------------------------------------


def test_missing_channel_returns_error() -> None:
    patches = [
        patch(
            "slack_orchestrator.callbacks.get_channel_id_from_context",
            return_value="",
        ),
        patch(
            "slack_orchestrator.callbacks.get_thread_id_from_context",
            return_value="",
        ),
    ]
    _apply_patches(patches)
    try:
        result = post_file_to_slack(content="hello", filename="test.txt")
        assert result["success"] is False
        assert result["error"] is not None
        assert "channel" in result["error"].lower()
    finally:
        _stop_patches(patches)


# ---------------------------------------------------------------------------
# Inline size guard
# ---------------------------------------------------------------------------


def test_inline_content_rejects_too_many_lines(slack_context) -> None:
    lines = "\n".join(f"row,{i}" for i in range(101))
    result = post_file_to_slack(content=f"a,b\n{lines}", filename="big.csv")
    assert result["success"] is False  # nosec
    assert "too large" in (result["error"] or "").lower()  # nosec
    assert "write_file" in (result["error"] or "")  # nosec
    assert "file_path" in (result["error"] or "")  # nosec


def test_inline_content_rejects_too_many_chars(slack_context) -> None:
    fat = "x" * 8_001
    result = post_file_to_slack(content=fat, filename="fat.txt")
    assert result["success"] is False  # nosec
    assert "too large" in (result["error"] or "").lower()  # nosec


def test_inline_content_allows_under_limit(slack_context) -> None:
    result = post_file_to_slack(content="a,b\n1,2\n3,4", filename="small.csv")
    assert result["success"] is True  # nosec


def test_file_mode_reads_from_code_executor(slack_context) -> None:
    """Executor-hosted paths must be fetched via /files/read, not local disk."""
    csv_body = "col1,col2\nv1,v2\nv3,v4\n"
    with (
        patch(
            "src.tools.csv_slack_tool.resolve_executor_hosted_path",
            return_value=("sess-1", "/workspace/exec/sess-1/results.csv"),
        ),
        patch(
            "src.tools.csv_slack_tool.executor_path_info",
            return_value={
                "name": "results.csv",
                "is_dir": False,
                "size": len(csv_body),
            },
        ),
        patch(
            "src.tools.csv_slack_tool.call_executor_file_op",
            return_value={"content": csv_body},
        ) as mock_read,
    ):
        result = post_file_to_slack(file_path="/tmp/results.csv")

    assert result["success"] is True  # nosec
    assert result["file_type"] == "csv"  # nosec
    assert result["total_lines"] == 2  # nosec
    mock_read.assert_called_once_with(
        "read",
        {"session_name": "sess-1", "path": "/workspace/exec/sess-1/results.csv"},
    )


def test_file_mode_executor_missing_file(slack_context) -> None:
    with (
        patch(
            "src.tools.csv_slack_tool.resolve_executor_hosted_path",
            return_value=("sess-1", "/workspace/exec/sess-1/missing.csv"),
        ),
        patch("src.tools.csv_slack_tool.executor_path_info", return_value=None),
        patch(
            "src.tools.csv_slack_tool.call_executor_file_op",
            return_value={
                "error": "File not found: /workspace/exec/sess-1/missing.csv"
            },
        ),
    ):
        result = post_file_to_slack(file_path="/tmp/missing.csv")

    assert result["success"] is False  # nosec
    assert "not found" in (result["error"] or "").lower()  # nosec


# ---------------------------------------------------------------------------
# Inline (content) mode — text and CSV
# ---------------------------------------------------------------------------


def _upload_v2_noop(*args, **kwargs) -> None:
    pass


@pytest.fixture()
def slack_context():
    mock_settings = MagicMock()
    mock_settings.SLACK_BOT_TOKEN = "xoxb-fake-token"
    mock_settings.allowed_paths_list = ["/tmp"]
    mock_settings.POST_FILE_TO_SLACK_MAX_INLINE_CHARS = 8_000
    mock_settings.POST_FILE_TO_SLACK_MAX_INLINE_LINES = 100

    patches = [
        patch(
            "slack_orchestrator.callbacks.get_channel_id_from_context",
            return_value=_FAKE_CHANNEL,
        ),
        patch(
            "slack_orchestrator.callbacks.get_thread_id_from_context",
            return_value=_FAKE_THREAD,
        ),
        patch("slack_sdk.WebClient.files_upload_v2", return_value={}),
        patch("slack_sdk.WebClient.chat_postMessage", return_value={}),
        patch("src.tools.csv_slack_tool.settings", mock_settings),
    ]
    for p in patches:
        p.start()
    yield
    for p in patches:
        p.stop()


@pytest.fixture()
def slack_client_mock():
    """Fixture that yields a MagicMock WebClient instance for call-level assertions.

    Patches ``src.tools.csv_slack_tool.WebClient`` so that every
    ``WebClient(token=...)`` call inside the tool returns the same mock client.
    Both ``files_upload_v2`` and ``chat_postMessage`` are pre-configured to
    return empty dicts so tests don't need to set them up themselves.
    """
    mock_settings = MagicMock()
    mock_settings.SLACK_BOT_TOKEN = "xoxb-fake-token"
    mock_settings.allowed_paths_list = ["/tmp"]
    mock_settings.POST_FILE_TO_SLACK_MAX_INLINE_CHARS = 8_000
    mock_settings.POST_FILE_TO_SLACK_MAX_INLINE_LINES = 100

    mock_client = MagicMock()
    mock_client.files_upload_v2.return_value = {}
    mock_client.chat_postMessage.return_value = {}

    patches = [
        patch(
            "slack_orchestrator.callbacks.get_channel_id_from_context",
            return_value=_FAKE_CHANNEL,
        ),
        patch(
            "slack_orchestrator.callbacks.get_thread_id_from_context",
            return_value=_FAKE_THREAD,
        ),
        patch("src.tools.csv_slack_tool.settings", mock_settings),
        patch("src.tools.csv_slack_tool.WebClient", return_value=mock_client),
    ]
    for p in patches:
        p.start()
    yield mock_client
    for p in patches:
        p.stop()


def test_content_mode_text_returns_text_file_type(slack_context) -> None:
    result = post_file_to_slack(content="line1\nline2\nline3", filename="log.txt")
    assert result["success"] is True
    assert result["file_type"] == "text"
    assert result["total_lines"] == 3


def test_content_mode_csv_returns_csv_file_type(slack_context) -> None:
    csv_content = "col1,col2\nval1,val2\nval3,val4"
    result = post_file_to_slack(content=csv_content, filename="data.csv")
    assert result["success"] is True
    assert result["file_type"] == "csv"
    assert result["total_lines"] == 2  # 2 data rows (header excluded)


def test_content_mode_missing_filename_returns_error(slack_context) -> None:
    result = post_file_to_slack(content="some data", filename="")
    assert result["success"] is False
    assert result["error"] is not None


# ---------------------------------------------------------------------------
# File mode — text, CSV, binary
# ---------------------------------------------------------------------------


def test_file_mode_text_file(slack_context) -> None:
    with tempfile.NamedTemporaryFile(
        suffix=".txt", mode="w", delete=False, encoding="utf-8"
    ) as f:
        f.write("alpha\nbeta\ngamma\n")
        tmp = f.name

    try:
        with (
            patch(
                "src.tools.csv_slack_tool.is_path_within_allowed_dirs",
                return_value=True,
            ),
            patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
        ):
            result = post_file_to_slack(file_path=tmp)
        assert result["success"] is True
        assert result["file_type"] == "text"
        assert result["total_lines"] == 3
    finally:
        Path(tmp).unlink(missing_ok=True)


def test_file_mode_csv_file(slack_context) -> None:
    with tempfile.NamedTemporaryFile(
        suffix=".csv", mode="w", delete=False, encoding="utf-8"
    ) as f:
        f.write("a,b,c\n1,2,3\n4,5,6\n7,8,9\n")
        tmp = f.name

    try:
        with (
            patch(
                "src.tools.csv_slack_tool.is_path_within_allowed_dirs",
                return_value=True,
            ),
            patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
        ):
            result = post_file_to_slack(file_path=tmp)
        assert result["success"] is True
        assert result["file_type"] == "csv"
        assert result["total_lines"] == 3  # 3 data rows
        assert result["preview_lines_shown"] <= 3
    finally:
        Path(tmp).unlink(missing_ok=True)


def test_file_mode_binary_pdf(slack_context) -> None:
    """Binary files should upload successfully with file_type='binary' and no text preview."""
    fake_pdf_bytes = b"%PDF-1.4 fake binary content \x00\x01\x02\x03"
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        f.write(fake_pdf_bytes)
        tmp = f.name

    try:
        with (
            patch(
                "src.tools.csv_slack_tool.is_path_within_allowed_dirs",
                return_value=True,
            ),
            patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
        ):
            result = post_file_to_slack(file_path=tmp)
        assert result["success"] is True
        assert result["file_type"] == "binary"
        assert result["total_lines"] == 0
        assert result["preview_lines_shown"] == 0
    finally:
        Path(tmp).unlink(missing_ok=True)


def test_file_mode_binary_png(slack_context) -> None:
    fake_png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        f.write(fake_png_bytes)
        tmp = f.name

    try:
        with (
            patch(
                "src.tools.csv_slack_tool.is_path_within_allowed_dirs",
                return_value=True,
            ),
            patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
        ):
            result = post_file_to_slack(file_path=tmp)
        assert result["success"] is True
        assert result["file_type"] == "binary"
        assert result["total_lines"] == 0
    finally:
        Path(tmp).unlink(missing_ok=True)


def test_file_mode_binary_xlsx(slack_context) -> None:
    fake_xlsx_bytes = b"PK\x03\x04" + b"\x00" * 50  # ZIP magic bytes (xlsx is a zip)
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as f:
        f.write(fake_xlsx_bytes)
        tmp = f.name

    try:
        with (
            patch(
                "src.tools.csv_slack_tool.is_path_within_allowed_dirs",
                return_value=True,
            ),
            patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
        ):
            result = post_file_to_slack(file_path=tmp)
        assert result["success"] is True
        assert result["file_type"] == "binary"
    finally:
        Path(tmp).unlink(missing_ok=True)


def test_file_mode_nonexistent_path_returns_error(slack_context) -> None:
    with (
        patch(
            "src.tools.csv_slack_tool.is_path_within_allowed_dirs", return_value=True
        ),
        patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
    ):
        result = post_file_to_slack(
            file_path="/tmp/this_file_does_not_exist_abc123.csv"
        )
    assert result["success"] is False
    assert result["error"] is not None


def test_file_mode_disallowed_path_returns_error(slack_context) -> None:
    with (
        patch(
            "src.tools.csv_slack_tool.is_path_within_allowed_dirs", return_value=False
        ),
        patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
    ):
        result = post_file_to_slack(file_path="/etc/passwd")
    assert result["success"] is False
    assert "denied" in (result["error"] or "").lower()


def test_file_mode_sensitive_path_returns_error(slack_context) -> None:
    with (
        patch(
            "src.tools.csv_slack_tool.is_path_within_allowed_dirs", return_value=True
        ),
        patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=True),
    ):
        result = post_file_to_slack(file_path="/tmp/secret.key")
    assert result["success"] is False
    assert "sensitive" in (result["error"] or "").lower()


# ---------------------------------------------------------------------------
# Extension preservation when title is set (Gap 3 fix)
# ---------------------------------------------------------------------------


def test_content_mode_preserves_extension_when_title_set(slack_context) -> None:
    """Slack filename must retain .csv extension even when a custom title is given."""
    result = post_file_to_slack(
        content="a,b\n1,2", filename="report.csv", title="Q4 Results"
    )
    assert result["success"] is True
    assert result["filename"].endswith(".csv"), (
        f"Expected .csv extension in filename, got: {result['filename']!r}"
    )


def test_content_mode_preserves_txt_extension_when_title_set(slack_context) -> None:
    result = post_file_to_slack(
        content="line1\nline2", filename="debug.log", title="Debug Log"
    )
    assert result["success"] is True
    assert result["filename"].endswith(".log"), (
        f"Expected .log extension in filename, got: {result['filename']!r}"
    )


def test_file_mode_preserves_pdf_extension_when_title_set(slack_context) -> None:
    """Binary PDF must keep .pdf extension in Slack filename when title overrides it."""
    fake_pdf_bytes = b"%PDF-1.4 test"
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        f.write(fake_pdf_bytes)
        tmp = f.name

    try:
        with (
            patch(
                "src.tools.csv_slack_tool.is_path_within_allowed_dirs",
                return_value=True,
            ),
            patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
        ):
            result = post_file_to_slack(file_path=tmp, title="Monthly Report")
        assert result["success"] is True
        assert result["filename"].endswith(".pdf"), (
            f"Expected .pdf extension in filename, got: {result['filename']!r}"
        )
    finally:
        Path(tmp).unlink(missing_ok=True)


def test_file_mode_no_double_extension_when_title_has_extension(slack_context) -> None:
    """If the title already includes the correct extension, don't append it again."""
    with tempfile.NamedTemporaryFile(
        suffix=".csv", mode="w", delete=False, encoding="utf-8"
    ) as f:
        f.write("x,y\n1,2\n")
        tmp = f.name

    try:
        with (
            patch(
                "src.tools.csv_slack_tool.is_path_within_allowed_dirs",
                return_value=True,
            ),
            patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
        ):
            result = post_file_to_slack(file_path=tmp, title="data.csv")
        assert result["success"] is True
        assert result["filename"].count(".csv") == 1, (
            f"Extension duplicated in filename: {result['filename']!r}"
        )
    finally:
        Path(tmp).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# CSV content sniffing — filename has no .csv extension
# ---------------------------------------------------------------------------


def test_looks_like_csv_with_valid_csv() -> None:
    assert _looks_like_csv("a,b,c\n1,2,3\n4,5,6") is True


def test_looks_like_csv_single_column_returns_false() -> None:
    assert _looks_like_csv("line1\nline2\nline3") is False


def test_looks_like_csv_empty_returns_false() -> None:
    assert _looks_like_csv("") is False


def test_looks_like_csv_single_row_returns_false() -> None:
    assert _looks_like_csv("a,b,c") is False


def test_looks_like_csv_inconsistent_columns_returns_false() -> None:
    assert _looks_like_csv("a,b,c\n1,2\n4,5,6") is False


def test_content_mode_sniffs_csv_when_filename_has_no_extension(slack_context) -> None:
    """CSV content with a plain filename (no .csv) should get file_type='csv'."""
    csv_content = "col1,col2,col3\nval1,val2,val3\nval4,val5,val6"
    result = post_file_to_slack(content=csv_content, filename="order_export_results")
    assert result["success"] is True
    assert result["file_type"] == "csv", (
        f"Expected file_type='csv' via sniffing, got {result['file_type']!r}"
    )
    assert result["filename"].endswith(".csv"), (
        f"Expected .csv appended to sniffed filename, got {result['filename']!r}"
    )


def test_content_mode_sniffs_csv_when_filename_has_txt_extension(slack_context) -> None:
    """CSV content with filename.txt should still get file_type='csv' via sniffing."""
    csv_content = "id,name,quantity\n1,Sample User,5\n2,Second User,8"
    result = post_file_to_slack(content=csv_content, filename="report.txt")
    assert result["success"] is True
    assert result["file_type"] == "csv"


def test_content_mode_plain_text_not_sniffed_as_csv(slack_context) -> None:
    """Plain prose text should remain file_type='text' even without .csv extension."""
    result = post_file_to_slack(
        content="Hello world\nThis is a log message", filename="log.txt"
    )
    assert result["success"] is True
    assert result["file_type"] == "text"


def test_file_mode_sniffs_csv_when_extension_is_missing(slack_context) -> None:
    """A file with no extension but CSV content should be detected as CSV."""
    csv_content = "user_id,email,status\n1,a@b.com,active\n2,c@d.com,inactive\n"
    with tempfile.NamedTemporaryFile(
        suffix="", mode="w", delete=False, encoding="utf-8"
    ) as f:
        f.write(csv_content)
        tmp = f.name

    try:
        with (
            patch(
                "src.tools.csv_slack_tool.is_path_within_allowed_dirs",
                return_value=True,
            ),
            patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
        ):
            result = post_file_to_slack(file_path=tmp)
        assert result["success"] is True
        assert result["file_type"] == "csv", (
            f"Expected file_type='csv' via file sniffing, got {result['file_type']!r}"
        )
    finally:
        Path(tmp).unlink(missing_ok=True)


def test_file_mode_sniffs_csv_when_extension_is_txt(slack_context) -> None:
    """A .txt file containing CSV data should be treated as CSV."""
    csv_content = "user_id,status,quantity\n100,FAIL,0\n200,PASS,50\n"
    with tempfile.NamedTemporaryFile(
        suffix=".txt", mode="w", delete=False, encoding="utf-8"
    ) as f:
        f.write(csv_content)
        tmp = f.name

    try:
        with (
            patch(
                "src.tools.csv_slack_tool.is_path_within_allowed_dirs",
                return_value=True,
            ),
            patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
        ):
            result = post_file_to_slack(file_path=tmp)
        assert result["success"] is True
        assert result["file_type"] == "csv"
    finally:
        Path(tmp).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# _build_slack_table_block — unit tests
# ---------------------------------------------------------------------------


def test_build_slack_table_block_returns_none_for_empty_headers() -> None:
    assert _build_slack_table_block([], []) is None


def test_build_slack_table_block_type_is_table() -> None:
    block = _build_slack_table_block(["col1", "col2"], [["a", "b"]])
    assert block is not None
    assert block["type"] == "table"


def test_build_slack_table_block_row_count_includes_header() -> None:
    block = _build_slack_table_block(["c1", "c2"], [["v1", "v2"], ["v3", "v4"]])
    assert block is not None
    # 1 header row + 2 data rows
    assert len(block["rows"]) == 3


def test_build_slack_table_block_header_cells_are_bold() -> None:
    block = _build_slack_table_block(["Name", "Age"], [])
    assert block is not None
    header_row = block["rows"][0]
    for cell in header_row:
        assert cell["type"] == "rich_text"
        section = cell["elements"][0]
        assert section["type"] == "rich_text_section"
        text_el = section["elements"][0]
        assert text_el.get("style", {}).get("bold") is True


def test_build_slack_table_block_data_cells_are_raw_text() -> None:
    block = _build_slack_table_block(["x"], [["hello"]])
    assert block is not None
    data_row = block["rows"][1]
    assert data_row[0]["type"] == "raw_text"
    assert data_row[0]["text"] == "hello"


def test_build_slack_table_block_truncates_to_max_columns() -> None:
    headers = [f"col{i}" for i in range(15)]
    rows = [[str(i) for i in range(15)]]
    block = _build_slack_table_block(headers, rows)
    assert block is not None
    # Each row should have at most _MAX_PREVIEW_COLUMNS cells
    for row in block["rows"]:
        assert len(row) <= 10


def test_build_slack_table_block_column_settings_match_columns() -> None:
    block = _build_slack_table_block(["a", "b", "c"], [])
    assert block is not None
    assert len(block["column_settings"]) == 3
    for setting in block["column_settings"]:
        assert setting["is_wrapped"] is False


# ---------------------------------------------------------------------------
# Slack Block Kit table delivery via chat_postMessage
# ---------------------------------------------------------------------------


def test_csv_content_mode_calls_chat_post_message(slack_client_mock) -> None:
    """CSV upload must trigger chat_postMessage with a Block Kit table block."""
    result = post_file_to_slack(
        content="col1,col2\nval1,val2\nval3,val4", filename="data.csv"
    )
    assert result["success"] is True
    slack_client_mock.chat_postMessage.assert_called_once()


def test_csv_content_mode_table_block_structure(slack_client_mock) -> None:
    """The blocks passed to chat_postMessage must contain a 'table' type block."""
    post_file_to_slack(content="a,b\n1,2\n3,4", filename="report.csv")

    call_kwargs = slack_client_mock.chat_postMessage.call_args.kwargs
    blocks = call_kwargs.get("blocks", [])
    table_blocks = [b for b in blocks if b.get("type") == "table"]
    assert len(table_blocks) == 1, f"Expected one table block, got: {blocks}"


def test_csv_content_mode_table_row_count(slack_client_mock) -> None:
    """Table block rows should be header + preview data rows."""
    csv_data = "h1,h2,h3\n" + "\n".join(f"r{i}a,r{i}b,r{i}c" for i in range(5))
    post_file_to_slack(content=csv_data, filename="data.csv")

    blocks = slack_client_mock.chat_postMessage.call_args.kwargs["blocks"]
    table_block = next(b for b in blocks if b.get("type") == "table")
    # 1 header row + 5 data rows
    assert len(table_block["rows"]) == 6


def test_csv_content_mode_initial_comment_has_no_md_table(slack_client_mock) -> None:
    """The files_upload_v2 initial_comment must not contain the old Markdown table syntax."""
    post_file_to_slack(content="x,y\n1,2", filename="data.csv")

    upload_kwargs = slack_client_mock.files_upload_v2.call_args.kwargs
    initial_comment = upload_kwargs.get("initial_comment", "")
    assert "| --- |" not in initial_comment
    assert "---" not in initial_comment or "|" not in initial_comment


def test_csv_content_mode_initial_comment_is_summary_only(slack_client_mock) -> None:
    """The initial_comment for CSV uploads should be the summary line only."""
    post_file_to_slack(content="col1,col2\nv1,v2\nv3,v4", filename="data.csv")

    upload_kwargs = slack_client_mock.files_upload_v2.call_args.kwargs
    initial_comment = upload_kwargs.get("initial_comment", "")
    assert "rows" in initial_comment
    assert "columns" in initial_comment
    # Must be a single line (no table content appended)
    assert "\n\n" not in initial_comment


def test_csv_column_truncation_footnote_in_blocks(slack_client_mock) -> None:
    """When columns exceed _MAX_PREVIEW_COLUMNS, a footnote rich_text block is appended."""
    headers = ",".join(f"col{i}" for i in range(12))
    data = ",".join(str(i) for i in range(12))
    post_file_to_slack(content=f"{headers}\n{data}", filename="wide.csv")

    blocks = slack_client_mock.chat_postMessage.call_args.kwargs["blocks"]
    # Should have table block + footnote rich_text block
    assert len(blocks) == 2
    footnote_block = blocks[1]
    assert footnote_block["type"] == "rich_text"
    # The footnote text should mention column counts
    section = footnote_block["elements"][0]["elements"][0]
    assert "columns" in section["text"]


def test_text_file_does_not_call_chat_post_message(slack_client_mock) -> None:
    """Non-CSV text files must not trigger a chat_postMessage call."""
    post_file_to_slack(content="Hello\nWorld", filename="log.txt")
    slack_client_mock.chat_postMessage.assert_not_called()


def test_csv_file_mode_calls_chat_post_message(slack_client_mock) -> None:
    """CSV in file mode must also trigger chat_postMessage with a table block."""
    with tempfile.NamedTemporaryFile(
        suffix=".csv", mode="w", delete=False, encoding="utf-8"
    ) as f:
        f.write("name,score\nalice,90\nbob,85\n")
        tmp = f.name

    try:
        with (
            patch(
                "src.tools.csv_slack_tool.is_path_within_allowed_dirs",
                return_value=True,
            ),
            patch("src.tools.csv_slack_tool.is_sensitive_path", return_value=False),
        ):
            result = post_file_to_slack(file_path=tmp)
        assert result["success"] is True
        slack_client_mock.chat_postMessage.assert_called_once()
        blocks = slack_client_mock.chat_postMessage.call_args.kwargs["blocks"]
        table_blocks = [b for b in blocks if b.get("type") == "table"]
        assert len(table_blocks) == 1
    finally:
        Path(tmp).unlink(missing_ok=True)


def test_csv_chat_message_uses_same_thread_ts(slack_client_mock) -> None:
    """chat_postMessage for CSV preview must use the same thread_ts as the upload."""
    post_file_to_slack(content="a,b\n1,2", filename="data.csv", thread_ts=_FAKE_THREAD)

    chat_kwargs = slack_client_mock.chat_postMessage.call_args.kwargs
    assert chat_kwargs.get("thread_ts") == _FAKE_THREAD
