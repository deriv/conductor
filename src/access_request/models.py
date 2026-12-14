"""Data models for pending access requests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


@dataclass
class ApprovalMessageRef:
    """Slack DM message carrying approve/deny buttons."""

    approver_slack_id: str
    dm_channel_id: str
    message_ts: str

    def to_dict(self) -> dict[str, str]:
        return {
            "approver_slack_id": self.approver_slack_id,
            "dm_channel_id": self.dm_channel_id,
            "message_ts": self.message_ts,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ApprovalMessageRef:
        return cls(
            approver_slack_id=str(data.get("approver_slack_id", "")),
            dm_channel_id=str(data.get("dm_channel_id", "")),
            message_ts=str(data.get("message_ts", "")),
        )


@dataclass
class PendingAccessRequest:
    """Row from ``pending_access_requests``."""

    id: str
    status: str
    requester_slack_id: str
    requestee: str
    requestee_slack_id: str | None
    reason: str | None
    access_level: str
    requester_channel_id: str | None
    requester_thread_ts: str | None
    approval_messages: list[ApprovalMessageRef]
    resolved_by_slack_id: str | None
    channel_post_channel_id: str | None
    channel_post_ts: str | None
    created_at: str | None
    resolved_at: str | None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> PendingAccessRequest:
        raw_msgs = row.get("approval_messages") or []
        if isinstance(raw_msgs, str):
            raw_msgs = json.loads(raw_msgs)
        messages = [
            ApprovalMessageRef.from_dict(m) for m in raw_msgs if isinstance(m, dict)
        ]
        return cls(
            id=str(row["id"]),
            status=str(row["status"]),
            requester_slack_id=str(row["requester_slack_id"]),
            requestee=str(row["requestee"]),
            requestee_slack_id=row.get("requestee_slack_id"),
            reason=row.get("reason"),
            access_level=str(row.get("access_level") or "read"),
            requester_channel_id=row.get("requester_channel_id"),
            requester_thread_ts=row.get("requester_thread_ts"),
            approval_messages=messages,
            resolved_by_slack_id=row.get("resolved_by_slack_id"),
            channel_post_channel_id=row.get("channel_post_channel_id"),
            channel_post_ts=row.get("channel_post_ts"),
            created_at=row.get("created_at"),
            resolved_at=row.get("resolved_at"),
        )
