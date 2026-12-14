"""Tests for the shared BigQuery tools instruction block."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.agents.factory import BIGQUERY_TOOLS_BLOCK, format_bigquery_tools_block
from src.config.settings import settings


def test_format_bigquery_tools_block_injects_runtime_limits() -> None:
    """format_bigquery_tools_block substitutes BigQuery limits from settings."""
    block = format_bigquery_tools_block()

    assert str(settings.BIGQUERY_MAX_BYTES_BILLED) in block  # nosec
    assert str(settings.BIGQUERY_QUERY_TIMEOUT_SECONDS) in block  # nosec
    assert "{BIGQUERY_MAX_BYTES_BILLED}" not in block  # nosec
    assert "{BIGQUERY_QUERY_TIMEOUT_SECONDS}" not in block  # nosec


def test_bigquery_tools_block_documents_all_tools() -> None:
    """BIGQUERY_TOOLS_BLOCK names every read-only BigQuery tool."""
    for tool_name in (
        "list_bigquery_datasets",
        "list_bigquery_tables",
        "get_bigquery_table_schema",
        "check_bigquery_column",
        "run_bigquery_query",
    ):
        assert tool_name in BIGQUERY_TOOLS_BLOCK  # nosec
