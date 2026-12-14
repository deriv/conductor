"""Tests for the standard-cron -> APScheduler day-of-week translation.

Regression coverage for the bug where a standard cron day-of-week digit
(0/7=Sun ... 6=Sat) was passed straight into APScheduler's CronTrigger, which
numbers weekdays from Monday=0 instead — so a job meant for "Tuesday"
(standard digit 2) silently fired on Wednesday. The fix rewrites digits as
day names, which both conventions already interpret identically.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from apscheduler.triggers.cron import CronTrigger

from src.cron.scheduler import _standard_to_apscheduler_dow

# (standard cron digit, expected day name)
_STANDARD_DIGIT_TO_NAME = [
    (0, "sun"),
    (1, "mon"),
    (2, "tue"),
    (3, "wed"),
    (4, "thu"),
    (5, "fri"),
    (6, "sat"),
    (7, "sun"),  # some crontab implementations accept 7 as Sunday too
]


def test_digit_mapping_matches_standard_to_apscheduler_convention() -> None:
    for standard, name in _STANDARD_DIGIT_TO_NAME:
        expr = f"0 15 * * {standard}"
        translated = _standard_to_apscheduler_dow(expr)
        assert translated == f"0 15 * * {name}", (
            f"standard digit {standard} should map to day name {name!r}, "
            f"got: {translated!r}"
        )


def test_range_mapping() -> None:
    # Standard "1-5" = Mon-Fri -> name form "mon-fri".
    assert _standard_to_apscheduler_dow("0 9 * * 1-5") == "0 9 * * mon-fri"


def test_comma_list_mapping() -> None:
    # Standard "0,2" = Sun,Tue -> name form "sun,tue".
    assert _standard_to_apscheduler_dow("0 9 * * 0,2") == "0 9 * * sun,tue"


def test_day_names_and_wildcard_pass_through_unchanged() -> None:
    assert _standard_to_apscheduler_dow("0 15 * * tue") == "0 15 * * tue"
    assert _standard_to_apscheduler_dow("0 15 * * *") == "0 15 * * *"


def test_malformed_expression_returned_unchanged() -> None:
    assert _standard_to_apscheduler_dow("not a cron expr") == "not a cron expr"


def test_out_of_range_digit_is_left_for_crontrigger_to_reject() -> None:
    """ "9" is not a valid standard day-of-week digit (valid range is 0-7).

    It must not be silently wrapped by modulo into a plausible-but-wrong day
    (e.g. 9 % 7 == 2 == "tue") — it should pass through unchanged so
    CronTrigger's own range validation rejects it loudly.
    """
    assert _standard_to_apscheduler_dow("0 15 * * 9") == "0 15 * * 9"
    with pytest.raises(ValueError, match="higher than the maximum value"):
        CronTrigger.from_crontab(_standard_to_apscheduler_dow("0 15 * * 9"))


def test_out_of_range_in_a_range_is_left_for_crontrigger_to_reject() -> None:
    assert _standard_to_apscheduler_dow("0 15 * * 1-9") == "0 15 * * 1-9"


def test_end_to_end_tuesday_expression_fires_on_tuesday_not_wednesday() -> None:
    """Reproduces the exact investigation scenario: "0 15 * * 2" meaning
    standard-cron Tuesday must fire on Tuesday once translated, not Wednesday.
    """
    tz = ZoneInfo("Asia/Shanghai")
    # A Tuesday, just after 15:00, so the *next* fire is a full week later.
    now = datetime(2026, 8, 4, 15, 12, 36, tzinfo=tz)

    trigger = CronTrigger.from_crontab(
        _standard_to_apscheduler_dow("0 15 * * 2"), timezone="Asia/Shanghai"
    )
    next_fire = trigger.get_next_fire_time(None, now)

    assert next_fire is not None
    assert next_fire.strftime("%A") == "Tuesday"
    assert next_fire == datetime(2026, 8, 11, 15, 0, 0, tzinfo=tz)


if __name__ == "__main__":
    test_digit_mapping_matches_standard_to_apscheduler_convention()
    test_range_mapping()
    test_comma_list_mapping()
    test_day_names_and_wildcard_pass_through_unchanged()
    test_malformed_expression_returned_unchanged()
    test_out_of_range_digit_is_left_for_crontrigger_to_reject()
    test_out_of_range_in_a_range_is_left_for_crontrigger_to_reject()
    test_end_to_end_tuesday_expression_fires_on_tuesday_not_wednesday()
    print("ok")
