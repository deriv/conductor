"""Tool for retrieving the current date and time in UTC."""

from datetime import UTC, datetime


def get_current_date() -> dict:
    """Get the current date and time in UTC.

    Use this tool whenever you need to know today's date or the current time,
    for example when reasoning about deadlines, relative dates ("last week",
    "next month"), time-sensitive queries, or when generating reports that
    must include an accurate timestamp.

    Returns:
        A dict with:
          - date: ISO-8601 date string (YYYY-MM-DD)
          - time: HH:MM:SS in UTC
          - datetime: Full ISO-8601 datetime string with timezone offset
          - day_of_week: Full weekday name, e.g. "Thursday"
          - epoch_seconds: Current time as a Unix epoch in **seconds** (int).
            Use this verbatim for ``to_ts`` and time-window parameters — do
            NOT hand-convert the date string to an epoch (that is error-prone).
          - epoch_seconds_1h_ago: ``epoch_seconds`` minus 3600, a ready-made
            ``from_ts`` for a 1-hour window ending now.
          - epoch_seconds_24h_ago: ``epoch_seconds`` minus 86400 (24 h).
          - epoch_seconds_72h_ago: ``epoch_seconds`` minus 259200 (72 h).

    """
    now = datetime.now(UTC)
    epoch_seconds = int(now.timestamp())
    return {
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        "datetime": now.isoformat(),
        "day_of_week": now.strftime("%A"),
        "epoch_seconds": epoch_seconds,
        "epoch_seconds_1h_ago": epoch_seconds - 3600,
        "epoch_seconds_24h_ago": epoch_seconds - 86400,
        "epoch_seconds_72h_ago": epoch_seconds - 259200,
    }
