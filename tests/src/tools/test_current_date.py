"""Unit tests for src.tools.current_date.get_current_date."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.tools.current_date import get_current_date


class TestGetCurrentDate:
    def test_returns_expected_keys(self) -> None:
        result = get_current_date()
        for key in (
            "date",
            "time",
            "datetime",
            "day_of_week",
            "epoch_seconds",
            "epoch_seconds_1h_ago",
            "epoch_seconds_24h_ago",
            "epoch_seconds_72h_ago",
        ):
            assert key in result  # nosec

    def test_epoch_seconds_is_int_and_current(self) -> None:
        before = int(datetime.now(UTC).timestamp())
        result = get_current_date()
        after = int(datetime.now(UTC).timestamp())
        assert isinstance(result["epoch_seconds"], int)  # nosec
        # Epoch must fall within the call window (no year-off drift).
        assert before <= result["epoch_seconds"] <= after + 1  # nosec

    def test_epoch_1h_ago_is_exactly_3600_less(self) -> None:
        result = get_current_date()
        assert result["epoch_seconds"] - result["epoch_seconds_1h_ago"] == 3600  # nosec

    def test_epoch_72h_ago_is_exactly_259200_less(self) -> None:
        result = get_current_date()
        assert result["epoch_seconds"] - result["epoch_seconds_72h_ago"] == 259200  # nosec

    def test_epoch_matches_date_year(self) -> None:
        result = get_current_date()
        year_from_epoch = datetime.fromtimestamp(
            result["epoch_seconds"], tz=UTC
        ).strftime("%Y")
        assert year_from_epoch == result["date"][:4]  # nosec
