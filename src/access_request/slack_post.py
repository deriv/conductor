"""Slack message templates for access request workflow."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from src.access_request.models import PendingAccessRequest

ACTION_APPROVE = "access_request_approve"
ACTION_DENY = "access_request_deny"
ACTION_GRANT = "access_request_grant"

_RESOLVED_TEXT_APPROVED = "Access request approved and posted to the channel."
_RESOLVED_TEXT_DENIED = "Access request denied."
_RESOLVED_TEXT_ALREADY = "This request was already resolved."

_RESOLVED_BLOCKS_APPROVED = [
    {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": f"_{_RESOLVED_TEXT_APPROVED}_",
            }
        ],
    }
]

_RESOLVED_BLOCKS_DENIED = [
    {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": f"_{_RESOLVED_TEXT_DENIED}_",
            }
        ],
    }
]

_RESOLVED_BLOCKS_ALREADY = [
    {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": f"_{_RESOLVED_TEXT_ALREADY}_",
            }
        ],
    }
]

_RESOLVED_TEXT_GRANTED = "Access granted — requester notified."
_RESOLVED_TEXT_ALREADY_GRANTED = "Access was already marked as granted."

_RESOLVED_BLOCKS_GRANTED = [
    {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": f"_{_RESOLVED_TEXT_GRANTED}_",
            }
        ],
    }
]

_RESOLVED_BLOCKS_ALREADY_GRANTED = [
    {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": f"_{_RESOLVED_TEXT_ALREADY_GRANTED}_",
            }
        ],
    }
]

_REASON_MAX_LEN = 500


def _escape_mrkdwn(text: str) -> str:
    escaped = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # Neutralize Slack mrkdwn formatting in user-supplied text.
    for ch in ("*", "_", "`", "~"):
        escaped = escaped.replace(ch, "")
    return escaped


def _truncate_reason(text: str) -> str:
    text = text.strip()
    if len(text) > _REASON_MAX_LEN:
        return text[:_REASON_MAX_LEN] + "…"
    return text


def _requestee_display(req: PendingAccessRequest) -> str:
    if req.requestee_slack_id:
        return f"<@{req.requestee_slack_id}>"
    return _escape_mrkdwn(req.requestee)


def _access_level_display(req: PendingAccessRequest) -> str:
    if req.access_level == "write":
        return "Write (`conductor write`)"
    return "Read-only (`conductor read`)"


def build_approver_dm_blocks(req: PendingAccessRequest) -> list[dict[str, Any]]:
    """Block Kit payload for approver DM with Approve/Deny buttons."""
    if req.reason:
        reason_line = f"*Reason:* {_truncate_reason(_escape_mrkdwn(req.reason))}"
    else:
        reason_line = "*Reason:* _(not provided)_"
    meta = {"request_id": req.id}
    meta_json = json.dumps(meta)
    return [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "Conductor access request — approval needed",
                "emoji": True,
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*Requestee:* {_requestee_display(req)}\n"
                    f"*Access level:* {_access_level_display(req)}\n"
                    f"*Requested by:* <@{req.requester_slack_id}>\n"
                    f"{reason_line}"
                ),
            },
        },
        {
            "type": "actions",
            "block_id": f"access_request_{req.id}",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Approve", "emoji": True},
                    "style": "primary",
                    "action_id": ACTION_APPROVE,
                    "value": meta_json,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Deny", "emoji": True},
                    "style": "danger",
                    "action_id": ACTION_DENY,
                    "value": meta_json,
                },
            ],
        },
    ]


def _iam_mention_section(iam_mentions: str) -> dict[str, Any] | None:
    """Dedicated section so Slack parses ``<!subteam^S...>`` and ``<@U...>`` reliably."""
    text = (iam_mentions or "").strip()
    if not text:
        return None
    return {
        "type": "section",
        "text": {"type": "mrkdwn", "text": text[:2900]},
    }


def build_channel_post_text(
    req: PendingAccessRequest,
    *,
    iam_mentions: str,
    include_grant_button: bool = True,
) -> tuple[str, list[dict[str, Any]]]:
    """Return fallback text and blocks for #announce_access_request."""
    requestee = _requestee_display(req)
    requester = f"<@{req.requester_slack_id}>"
    reason = (
        _truncate_reason(_escape_mrkdwn(req.reason))
        if req.reason
        else "_(not provided)_"
    )
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    mention_text = (iam_mentions or "").strip()

    text = f"Conductor access request for {requestee} (requested by {requester})." + (
        f" {mention_text}" if mention_text else ""
    )
    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "Conductor access request",
                "emoji": True,
            },
        },
    ]
    mention_section = _iam_mention_section(mention_text)
    if mention_section:
        blocks.append(mention_section)
    blocks.append(
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"Please provision Conductor access for {requestee}.\n\n"
                    f"*Access level:* {_access_level_display(req)}\n"
                    f"*Requested by:* {requester}\n"
                    f"*Reason:* {reason}\n"
                    f"*Submitted:* {now}"
                ),
            },
        }
    )
    if not mention_text:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": "_IAM mentions not configured_"},
                ],
            }
        )
    if include_grant_button:
        meta = {"request_id": req.id}
        meta_json = json.dumps(meta)
        blocks.append(
            {
                "type": "actions",
                "block_id": f"access_request_grant_{req.id}",
                "elements": [
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": "Access granted",
                            "emoji": True,
                        },
                        "style": "primary",
                        "action_id": ACTION_GRANT,
                        "value": meta_json,
                    },
                ],
            }
        )
    return text, blocks


def resolved_text_for_decision(decision: str, already_resolved: bool = False) -> str:
    if already_resolved:
        return _RESOLVED_TEXT_ALREADY
    if decision == "approve":
        return _RESOLVED_TEXT_APPROVED
    return _RESOLVED_TEXT_DENIED


def resolved_blocks_for_decision(
    decision: str, already_resolved: bool = False
) -> list[dict]:
    if already_resolved:
        return _RESOLVED_BLOCKS_ALREADY
    if decision == "approve":
        return _RESOLVED_BLOCKS_APPROVED
    return _RESOLVED_BLOCKS_DENIED


def channel_post_blocks_after_grant(
    req: PendingAccessRequest,
    *,
    iam_mentions: str,
    already_granted: bool = False,
) -> list[dict[str, Any]]:
    """Channel announcement blocks with grant button replaced by status context."""
    _text, blocks = build_channel_post_text(
        req,
        iam_mentions=iam_mentions,
        include_grant_button=False,
    )
    resolved = (
        _RESOLVED_BLOCKS_ALREADY_GRANTED
        if already_granted
        else _RESOLVED_BLOCKS_GRANTED
    )
    blocks.extend(resolved)
    return blocks


def channel_post_text_after_grant(*, already_granted: bool = False) -> str:
    if already_granted:
        return _RESOLVED_TEXT_ALREADY_GRANTED
    return _RESOLVED_TEXT_GRANTED
