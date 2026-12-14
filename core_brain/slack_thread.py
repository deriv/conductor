"""Slack thread identifiers shared by listener and query tools."""

from __future__ import annotations

from typing import Any


def slack_thread_root_ts(msg: dict[str, Any], message_ts: str) -> str:
    """Slack thread key: parent ``thread_ts`` for replies, else the message's own ``ts``."""
    tt = msg.get("thread_ts")
    if tt is not None and str(tt).strip():
        return str(tt).strip()
    return str(message_ts).strip()
