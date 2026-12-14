"""Tests for src.tools.staged_file_reader."""

import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import src.tools.staged_file_reader as target_module
from src.tools.staged_file_reader import (
    _validate_object_path,
    read_staged_file,
)

# ---------------------------------------------------------------------------
# _validate_object_path
# ---------------------------------------------------------------------------


class TestValidateObjectPath:
    def test_empty_string_is_invalid(self) -> None:
        assert _validate_object_path("") is not None  # nosec

    def test_whitespace_only_is_invalid(self) -> None:
        assert _validate_object_path("   ") is not None  # nosec

    def test_leading_slash_is_invalid(self) -> None:
        assert _validate_object_path("/bucket/key.csv") is not None  # nosec

    def test_dotdot_component_is_invalid(self) -> None:
        assert _validate_object_path("thread/../secret.csv") is not None  # nosec

    def test_overlength_path_is_invalid(self) -> None:
        long_path = "a" * 513
        assert _validate_object_path(long_path) is not None  # nosec

    def test_valid_path_returns_none(self) -> None:
        assert _validate_object_path("1716559200.123/abc123_report.csv") is None  # nosec

    def test_valid_path_with_underscores_and_dots(self) -> None:
        assert _validate_object_path("ts_1234/abc_def.log") is None  # nosec


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_cache_file(content: str) -> Path:
    """Write *content* to a temp file and return its Path."""
    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix=".tmp", delete=False, encoding="utf-8"
    )
    tmp.write(content)
    tmp.flush()
    tmp.close()
    return Path(tmp.name)


def _patch_cache(cache_file: Path):
    """Context manager: patch _ensure_cached to return *cache_file*."""
    return patch.object(target_module, "_ensure_cached", return_value=cache_file)


# ---------------------------------------------------------------------------
# CSV mode
# ---------------------------------------------------------------------------


class TestReadStagedFileCsvMode:
    def test_first_batch_returns_headers_and_rows(self) -> None:
        csv_content = "sku,quantity\nitem-1,5\nitem-2,2\n"
        cache_file = _make_cache_file(csv_content)

        with _patch_cache(cache_file):
            result = read_staged_file("thread/report.csv", start_line=1, max_lines=10)

        assert result["error"] is None  # nosec
        assert result["file_type"] == "csv"  # nosec
        assert result["headers"] == ["sku", "quantity"]  # nosec
        assert len(result["rows"]) == 2  # nosec
        assert result["rows"][0] == {"sku": "item-1", "quantity": "5"}  # nosec
        assert result["content"] == ""  # nosec

    def test_headers_always_present_on_second_batch(self) -> None:
        rows = "\n".join(f"row{i},{i}" for i in range(10))
        csv_content = f"col_a,col_b\n{rows}\n"
        cache_file = _make_cache_file(csv_content)

        with _patch_cache(cache_file):
            first = read_staged_file("thread/data.csv", start_line=1, max_lines=3)
            second = read_staged_file(
                "thread/data.csv",
                start_line=first["next_start_line"],
                max_lines=3,
            )

        assert second["headers"] == ["col_a", "col_b"]  # nosec
        assert second["error"] is None  # nosec

    def test_pagination_exhausts_file(self) -> None:
        csv_content = "id\n1\n2\n3\n4\n5\n"
        cache_file = _make_cache_file(csv_content)
        collected: list[dict] = []

        with _patch_cache(cache_file):
            batch = read_staged_file("thread/ids.csv", start_line=1, max_lines=2)
            collected.extend(batch["rows"])
            while batch["next_start_line"] is not None:
                batch = read_staged_file(
                    "thread/ids.csv",
                    start_line=batch["next_start_line"],
                    max_lines=2,
                )
                collected.extend(batch["rows"])

        assert len(collected) == 5  # nosec
        assert batch["next_start_line"] is None  # nosec

    def test_token_limit_truncates_batch(self) -> None:
        csv_content = "col\n" + "\n".join("x" * 200 for _ in range(50)) + "\n"
        cache_file = _make_cache_file(csv_content)

        with (
            _patch_cache(cache_file),
            patch.object(target_module.settings, "MAX_TOKEN_LENGTH", 300),
        ):
            result = read_staged_file("thread/big.csv", start_line=1, max_lines=50)

        assert result["is_truncated"] is True  # nosec
        assert result["truncation_reason"] == "token_limit"  # nosec
        assert len(result["rows"]) < 50  # nosec

    def test_file_type_override_reads_csv_named_txt(self) -> None:
        csv_content = "x,y\n1,2\n3,4\n"
        cache_file = _make_cache_file(csv_content)

        with _patch_cache(cache_file):
            result = read_staged_file(
                "thread/export.txt", start_line=1, max_lines=10, file_type="csv"
            )

        assert result["file_type"] == "csv"  # nosec
        assert result["headers"] == ["x", "y"]  # nosec
        assert result["error"] is None  # nosec


# ---------------------------------------------------------------------------
# Text mode
# ---------------------------------------------------------------------------


class TestReadStagedFileTextMode:
    def test_first_chunk_returns_content(self) -> None:
        text_content = "line one\nline two\nline three\n"
        cache_file = _make_cache_file(text_content)

        with _patch_cache(cache_file):
            result = read_staged_file("thread/log.txt", start_line=1, max_lines=10)

        assert result["error"] is None  # nosec
        assert result["file_type"] == "text"  # nosec
        assert "line one" in result["content"]  # nosec
        assert result["headers"] == []  # nosec
        assert result["rows"] == []  # nosec

    def test_pagination_exhausts_file(self) -> None:
        lines = [f"L{i}" for i in range(10)]
        text_content = "\n".join(lines) + "\n"
        cache_file = _make_cache_file(text_content)
        all_content = ""

        with _patch_cache(cache_file):
            chunk = read_staged_file("thread/file.log", start_line=1, max_lines=3)
            all_content += chunk["content"]
            while chunk["next_start_line"] is not None:
                chunk = read_staged_file(
                    "thread/file.log",
                    start_line=chunk["next_start_line"],
                    max_lines=3,
                )
                all_content += chunk["content"]

        assert chunk["next_start_line"] is None  # nosec
        for line in lines:
            assert line in all_content  # nosec

    def test_token_limit_truncates_chunk(self) -> None:
        text_content = "\n".join("word " * 100 for _ in range(20)) + "\n"
        cache_file = _make_cache_file(text_content)

        with (
            _patch_cache(cache_file),
            patch.object(target_module.settings, "MAX_TOKEN_LENGTH", 200),
        ):
            result = read_staged_file("thread/big.log", start_line=1, max_lines=20)

        assert result["is_truncated"] is True  # nosec
        assert result["truncation_reason"] == "token_limit"  # nosec

    def test_file_type_override_reads_text_named_csv(self) -> None:
        text_content = "not,csv\nformat\n"
        cache_file = _make_cache_file(text_content)

        with _patch_cache(cache_file):
            result = read_staged_file(
                "thread/data.csv", start_line=1, max_lines=10, file_type="text"
            )

        assert result["file_type"] == "text"  # nosec
        assert "not,csv" in result["content"]  # nosec


# ---------------------------------------------------------------------------
# Error cases
# ---------------------------------------------------------------------------


class TestReadStagedFileErrors:
    def test_invalid_object_path_returns_error(self) -> None:
        result = read_staged_file("", start_line=1)

        assert result["error"] is not None  # nosec
        assert result["rows"] == []  # nosec
        assert result["headers"] == []  # nosec
        assert result["content"] == ""  # nosec
        assert result["total_lines"] == 0  # nosec
        assert result["next_start_line"] is None  # nosec

    def test_dotdot_traversal_returns_error(self) -> None:
        result = read_staged_file("../../etc/passwd")

        assert result["error"] is not None  # nosec

    def test_download_failure_returns_error(self) -> None:
        with patch.object(
            target_module, "_ensure_cached", side_effect=RuntimeError("download failed")
        ):
            result = read_staged_file("thread/missing.csv")

        assert result["error"] is not None  # nosec
        assert "download failed" in result["error"]  # nosec
        assert result["rows"] == []  # nosec

    def test_all_safe_defaults_on_error(self) -> None:
        with patch.object(
            target_module, "_ensure_cached", side_effect=RuntimeError("oops")
        ):
            result = read_staged_file("thread/x.csv")

        assert result["is_truncated"] is False  # nosec
        assert result["token_count"] == 0  # nosec
        assert result["lines_read"] == 0  # nosec
        assert result["truncation_reason"] is None  # nosec
