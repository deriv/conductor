"""Business logic for Conductor access request create/resolve."""

from __future__ import annotations

import re
import uuid

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from src.access_request.models import ApprovalMessageRef, PendingAccessRequest
from src.access_request.slack_post import (
    build_approver_dm_blocks,
    build_channel_post_text,
    channel_post_blocks_after_grant,
    channel_post_text_after_grant,
    resolved_blocks_for_decision,
    resolved_text_for_decision,
)
from src.access_request.store import AccessRequestStore, get_access_request_store
from src.access_request.verification import verify_new_access_request
from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

_SLACK_MENTION_RE = re.compile(r"<@([A-Za-z0-9]+)>")
_SLACK_USER_ID_RE = re.compile(r"^[UW][A-Z0-9]{8,}$")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")
# ponytail: broad intent marker — not an exhaustive phrase list; pairs with structural bindings below.
_ACCESS_INTENT_RE = re.compile(
    r"(?i)(?<!\w)(?:"
    r"conductor|"
    r"access(?:\s+request|\s+level)?|"
    r"(?:read|write)(?:[\s-]only)?(?:\s+access)?|"
    r"onboard(?:ing)?|"
    r"provision(?:ing)?|"
    r"request(?:ing)?|"
    r"(?:give|get|grant|need(?:s)?)(?:\s+\w+){0,4}(?:access|conductor)"
    r")(?!\w)"
)
_REQUEST_FOR_TARGET_RE = re.compile(
    r"(?i)\brequest(?:ing)?(?:\s+\w+){0,8}\s+for\s+"
    r"(?:<@([A-Z0-9]+)>|([\w.+-]+@[\w.-]+\.\w+))"
)
_MENTION_NEEDS_ACCESS_RE = re.compile(
    r"(?i)<@([A-Z0-9]+)>\s+"
    r"(?:needs|need|requires|should\s+(?:have|get)|wants?)"
    r"(?:\s+\w+){0,6}\s+(?:access|conductor)"
)
_FOR_WINDOW_CHARS = 80


def _bot_user_ids_to_exclude() -> frozenset[str]:
    raw = settings.SLACK_BOTS_USER_ID or ""
    return frozenset(uid.strip() for uid in raw.split(",") if uid.strip())


def _build_excluded_user_ids(
    requester_slack_id: str,
    exclude_user_ids: frozenset[str] | None,
) -> set[str]:
    excluded = set(exclude_user_ids or frozenset())
    excluded.update(_bot_user_ids_to_exclude())
    if requester_slack_id:
        excluded.add(requester_slack_id)
    return excluded


def _has_access_request_intent(text: str) -> bool:
    return bool(_ACCESS_INTENT_RE.search(text or ""))


def _colleague_mentions(text: str, excluded: set[str]) -> list[str]:
    seen: set[str] = set()
    mentions: list[str] = []
    for match in _SLACK_MENTION_RE.finditer(text or ""):
        uid = match.group(1).upper()
        if uid in excluded or uid in seen:
            continue
        seen.add(uid)
        mentions.append(f"<@{uid}>")
    return mentions


def _target_in_for_window(
    text: str,
    *,
    excluded_uids: set[str],
    requester_email: str | None,
) -> str | None:
    """Return a mention or email bound by ``for …`` (e.g. ``for @user``, ``for your access @user``)."""
    requester_email_lower = (requester_email or "").strip().lower()
    for match in re.finditer(r"(?i)\bfor\b", text or ""):
        window = text[match.end() : match.end() + _FOR_WINDOW_CHARS]
        mention = _SLACK_MENTION_RE.search(window)
        if mention:
            uid = mention.group(1).upper()
            if uid not in excluded_uids:
                return f"<@{uid}>"
        email_match = _EMAIL_RE.search(window)
        if email_match:
            email = email_match.group(0).lower()
            if email != requester_email_lower:
                return email
    return None


def _explicit_access_request_target(
    text: str,
    *,
    excluded_uids: set[str],
    requester_email: str | None,
) -> str | None:
    """Structured ``request … for @user/email`` or ``@user needs access`` bindings."""
    requester_email_lower = (requester_email or "").strip().lower()
    for match in _REQUEST_FOR_TARGET_RE.finditer(text or ""):
        uid = (match.group(1) or "").upper()
        if uid and uid not in excluded_uids:
            return f"<@{uid}>"
        email = (match.group(2) or "").strip().lower()
        if email and email != requester_email_lower:
            return email
    for match in _MENTION_NEEDS_ACCESS_RE.finditer(text or ""):
        uid = (match.group(1) or "").upper()
        if uid and uid not in excluded_uids:
            return f"<@{uid}>"
    return None


def infer_requestee_from_conversation(
    conversation_text: str,
    *,
    requester_slack_id: str,
    requester_email: str | None = None,
    exclude_user_ids: frozenset[str] | None = None,
) -> str | None:
    """Infer requestee from access-request intent plus structural cues in *conversation_text*."""
    text = conversation_text or ""
    if not text.strip() or not _has_access_request_intent(text):
        return None

    excluded_uids = _build_excluded_user_ids(requester_slack_id, exclude_user_ids)

    for resolver in (
        lambda: _explicit_access_request_target(
            text, excluded_uids=excluded_uids, requester_email=requester_email
        ),
        lambda: _target_in_for_window(
            text, excluded_uids=excluded_uids, requester_email=requester_email
        ),
    ):
        target = resolver()
        if target:
            return target

    colleagues = _colleague_mentions(text, excluded_uids)
    if len(colleagues) == 1:
        return colleagues[0]
    return None


def _requestee_identity(value: str) -> tuple[str | None, str | None]:
    """Return ``(slack_user_id, normalized_email)`` for comparison."""
    display, uid = normalize_requestee(value)
    email = display.lower() if uid is None and "@" in display else None
    return uid, email


def proxy_requestee_allowed_in_conversation(
    normalized_requestee: str,
    conversation_text: str,
    *,
    requester_slack_id: str,
    requester_email: str | None = None,
    exclude_user_ids: frozenset[str] | None = None,
) -> bool:
    """True when *normalized_requestee* is self or explicitly inferable from the message."""
    if _requestee_matches_requester(
        normalized_requestee, requester_slack_id, requester_email
    ):
        return True
    inferred = infer_requestee_from_conversation(
        conversation_text,
        requester_slack_id=requester_slack_id,
        requester_email=requester_email,
        exclude_user_ids=exclude_user_ids,
    )
    if not inferred:
        return False
    req_uid, req_email = _requestee_identity(normalized_requestee)
    inf_uid, inf_email = _requestee_identity(inferred)
    if req_uid and inf_uid:
        return req_uid == inf_uid
    if req_email and inf_email:
        return req_email == inf_email
    return normalized_requestee.strip().lower() == inferred.strip().lower()


def _requestee_matches_requester(
    normalized: str,
    requester_slack_id: str,
    requester_email: str | None,
) -> bool:
    lowered = (normalized or "").strip().lower()
    if lowered in {"me", "myself", "self", "you"}:
        return True
    display, uid = normalize_requestee(normalized)
    if uid and uid == requester_slack_id:
        return True
    email = (requester_email or "").strip().lower()
    if email and (lowered == email or display.lower() == email):
        return True
    return False


def resolve_access_requestee(
    raw_requestee: str,
    *,
    requester_slack_id: str,
    requester_email: str | None = None,
    conversation_text: str = "",
    exclude_user_ids: frozenset[str] | None = None,
) -> str:
    """Resolve requestee, preferring an @mentioned colleague over the requester."""
    normalized = (raw_requestee or "").strip()
    if normalized.lower() in {"me", "myself", "self"}:
        normalized = f"<@{requester_slack_id}>"
    inferred = infer_requestee_from_conversation(
        conversation_text,
        requester_slack_id=requester_slack_id,
        requester_email=requester_email,
        exclude_user_ids=exclude_user_ids,
    )
    if inferred and _requestee_matches_requester(
        normalized, requester_slack_id, requester_email
    ):
        return inferred
    return normalized


def parse_approver_user_ids() -> list[str]:
    return [
        uid.strip()
        for uid in settings.ACCESS_REQUEST_APPROVER_USER_IDS.split(",")
        if uid.strip()
    ]


def parse_grantor_user_ids() -> list[str]:
    """User IDs allowed to click *Access granted* in #announce_access_request.

    ponytail: extracts ``<@U...>`` from ``ACCESS_REQUEST_IAM_MENTIONS`` only;
    subteam members are not expanded — add explicit ``<@U...>`` mentions there.
    """
    mentions = settings.ACCESS_REQUEST_IAM_MENTIONS or ""
    ids = [m.group(1).upper() for m in _SLACK_MENTION_RE.finditer(mentions)]
    return list(dict.fromkeys(ids))


def normalize_requestee(raw: str) -> tuple[str, str | None]:
    """Return (display_label, slack_user_id_or_none)."""
    text = (raw or "").strip()
    if not text:
        return "", None
    match = _SLACK_MENTION_RE.search(text)
    if match:
        uid = match.group(1).upper()
        return f"<@{uid}>", uid
    if _SLACK_USER_ID_RE.match(text):
        uid = text.upper()
        return f"<@{uid}>", uid
    if "@" in text:
        return text.lower(), None
    return text, None


def normalize_access_level(raw: str) -> str:
    """Normalize user/agent input to ``read`` or ``write``."""
    text = (raw or "").strip().lower().replace("_", "-").replace("/", "-")
    if not text:
        raise ValueError("access_level is required — use 'read' or 'write'")
    if text in {"read", "ro", "read-only", "readonly"}:
        return "read"
    if text in {"write", "rw", "read-write", "readwrite", "full"}:
        return "write"
    raise ValueError("access_level must be 'read' or 'write'")


def _slack_client() -> WebClient:
    token = settings.SLACK_BOT_TOKEN
    if not token:
        raise ValueError("SLACK_BOT_TOKEN is not configured")
    return WebClient(token=token)


def _pending_request_stub(
    *,
    request_id: str,
    requester_slack_id: str,
    display: str,
    requestee_slack_id: str | None,
    reason: str | None,
    level: str,
    requester_channel_id: str | None,
    requester_thread_ts: str | None,
) -> PendingAccessRequest:
    return PendingAccessRequest(
        id=request_id,
        status="pending",
        requester_slack_id=requester_slack_id,
        requestee=display,
        requestee_slack_id=requestee_slack_id,
        reason=reason,
        access_level=level,
        requester_channel_id=requester_channel_id,
        requester_thread_ts=requester_thread_ts,
        approval_messages=[],
        resolved_by_slack_id=None,
        channel_post_channel_id=None,
        channel_post_ts=None,
        created_at=None,
        resolved_at=None,
    )


def _post_approval_to_announce_channel(
    client: WebClient,
    req: PendingAccessRequest,
) -> tuple[str, str]:
    """Post an approved request to the announce channel. Returns (channel_id, ts)."""
    channel_id = settings.SLACK_ANNOUNCE_ACCESS_REQUEST_CHANNEL_ID.strip()
    if not channel_id:
        raise ValueError("SLACK_ANNOUNCE_ACCESS_REQUEST_CHANNEL_ID is not configured")
    iam_mentions = settings.ACCESS_REQUEST_IAM_MENTIONS.strip()
    text, blocks = build_channel_post_text(req, iam_mentions=iam_mentions)
    posted = client.chat_postMessage(channel=channel_id, text=text, blocks=blocks)
    ts = posted.get("ts", "")
    if not ts:
        raise RuntimeError("Slack channel post returned no message ts")
    return channel_id, ts


async def _finish_approved_request(
    client: WebClient,
    db: AccessRequestStore,
    req: PendingAccessRequest,
) -> PendingAccessRequest:
    """Channel post, mark posted, refresh approver DMs, and notify requester."""
    channel_id, channel_ts = _post_approval_to_announce_channel(client, req)
    posted_row = await db.mark_posted(
        req.id,
        channel_post_channel_id=channel_id,
        channel_post_ts=channel_ts,
    )
    updated = posted_row if posted_row is not None else req
    _update_approver_messages(client, updated, "approve", already_resolved=False)
    _notify_requester(client, updated, "approve")
    return updated


async def recover_stuck_approved_requests(
    *,
    older_than_minutes: int | None = None,
    store: AccessRequestStore | None = None,
) -> dict[str, int | str]:
    """Retry channel post for ``approved`` rows stuck without a Slack announcement.

    ponytail: startup sweep only; no periodic scheduler — re-run on next deploy/restart.
    """
    minutes = (
        older_than_minutes
        if older_than_minutes is not None
        else settings.ACCESS_REQUEST_STUCK_APPROVED_MINUTES
    )
    db = store or get_access_request_store()
    stuck = await db.find_stuck_approved(older_than_minutes=minutes)
    if not stuck:
        return {"recovered": 0, "failed": 0}

    if not settings.SLACK_ANNOUNCE_ACCESS_REQUEST_CHANNEL_ID.strip():
        logger.warning(
            "access_request_stuck_recovery_skipped_no_channel",
            count=len(stuck),
        )
        return {
            "recovered": 0,
            "failed": len(stuck),
            "skipped": "channel_not_configured",
        }

    client = _slack_client()
    recovered = 0
    failed = 0
    for req in stuck:
        try:
            await _finish_approved_request(client, db, req)
            recovered += 1
            logger.info("access_request_stuck_recovery_ok", request_id=req.id)
        except Exception as exc:  # noqa: BLE001 — continue sweep on per-row failure
            failed += 1
            logger.warning(
                "access_request_stuck_recovery_failed",
                request_id=req.id,
                error=str(exc),
            )

    if failed:
        logger.warning(
            "access_request_stuck_recovery_summary",
            recovered=recovered,
            failed=failed,
            total=len(stuck),
        )
    return {"recovered": recovered, "failed": failed}


async def create_conductor_access_request_record(
    *,
    requester_slack_id: str,
    requestee: str,
    access_level: str,
    reason: str = "",
    requester_channel_id: str | None = None,
    requester_thread_ts: str | None = None,
    store: AccessRequestStore | None = None,
) -> PendingAccessRequest:
    """Create pending request and DM all configured approvers."""
    approver_ids = parse_approver_user_ids()
    if not approver_ids:
        raise ValueError(
            "ACCESS_REQUEST_APPROVER_USER_IDS is not configured; cannot submit request."
        )

    display, requestee_slack_id = normalize_requestee(requestee)
    if not display:
        raise ValueError("requestee is required")
    level = normalize_access_level(access_level)
    trimmed_reason = (reason or "").strip() or None

    client = _slack_client()
    db = store or get_access_request_store()
    await verify_new_access_request(
        requestee_display=display,
        requestee_slack_id=requestee_slack_id,
        access_level=level,
        slack_client=client,
        store=db,
    )

    # Generate the ID before sending DMs so it can be embedded in the action buttons.
    # The DB row is only inserted after at least one DM succeeds, eliminating the
    # orphan-row window (stuck pending row with no approver DMs) on crash.
    request_id = str(uuid.uuid4())
    req_stub = _pending_request_stub(
        request_id=request_id,
        requester_slack_id=requester_slack_id,
        display=display,
        requestee_slack_id=requestee_slack_id,
        reason=trimmed_reason,
        level=level,
        requester_channel_id=requester_channel_id,
        requester_thread_ts=requester_thread_ts,
    )
    blocks = build_approver_dm_blocks(req_stub)

    approval_messages: list[ApprovalMessageRef] = []
    for approver_id in approver_ids:
        try:
            dm = client.conversations_open(users=approver_id)
            dm_channel = (dm.get("channel") or {}).get("id", "")
            if not dm_channel:
                logger.warning(
                    "access_request_dm_open_failed",
                    request_id=request_id,
                    approver_id=approver_id,
                )
                continue
            posted = client.chat_postMessage(
                channel=dm_channel,
                text=f"Conductor access request for {display} — approval needed",
                blocks=blocks,
            )
            ts = posted.get("ts", "")
            if ts:
                approval_messages.append(
                    ApprovalMessageRef(
                        approver_slack_id=approver_id,
                        dm_channel_id=dm_channel,
                        message_ts=ts,
                    )
                )
        except SlackApiError as exc:
            logger.warning(
                "access_request_approver_dm_failed",
                request_id=request_id,
                approver_id=approver_id,
                error=str(exc),
            )

    if not approval_messages:
        raise RuntimeError("Failed to notify any approver via Slack DM")

    try:
        req = await db.create(
            request_id=request_id,
            requester_slack_id=requester_slack_id,
            requestee=display,
            requestee_slack_id=requestee_slack_id,
            reason=trimmed_reason,
            access_level=level,
            requester_channel_id=requester_channel_id,
            requester_thread_ts=requester_thread_ts,
            approval_messages=approval_messages,
        )
    except Exception as exc:
        logger.exception(
            "access_request_create_db_failed",
            request_id=request_id,
            error=str(exc),
        )
        _notify_requester_create_failed(
            client,
            requester_slack_id=requester_slack_id,
            requester_channel_id=requester_channel_id,
            requester_thread_ts=requester_thread_ts,
            requestee=display,
        )
        _notify_approvers_create_failed(client, approval_messages, requestee=display)
        raise
    logger.info(
        "access_request_created",
        request_id=req.id,
        requester=requester_slack_id,
        requestee=display,
        approvers_notified=len(approval_messages),
    )
    return req


async def resolve_access_request(
    *,
    request_id: str,
    decision: str,
    actor_slack_id: str,
    store: AccessRequestStore | None = None,
) -> dict:
    """Approve or deny a pending request. Returns result dict for API/Slack handler."""
    if decision not in ("approve", "deny"):
        raise ValueError("decision must be 'approve' or 'deny'")

    allowed = parse_approver_user_ids()
    if actor_slack_id not in allowed:
        return {"ok": False, "error": "forbidden", "status_code": 403}

    db = store or get_access_request_store()
    req = await db.get(request_id)
    if req is None:
        return {"ok": False, "error": "not_found", "status_code": 404}

    client = _slack_client()
    if req.status != "pending":
        _update_approver_messages(
            client,
            req,
            "approve" if req.status in ("approved", "posted") else "deny",
            already_resolved=True,
        )
        return {
            "ok": True,
            "already_resolved": True,
            "status": req.status,
            "request": req,
        }

    if decision == "approve":
        channel_id = settings.SLACK_ANNOUNCE_ACCESS_REQUEST_CHANNEL_ID.strip()
        if not channel_id:
            return {
                "ok": False,
                "error": "channel_not_configured",
                "status_code": 503,
            }

    # Acquire the pending row before any side effects (Slack channel post).
    updated = await db.resolve_pending(
        request_id,
        decision=decision,
        resolved_by_slack_id=actor_slack_id,
    )
    if updated is None:
        updated = await db.get(request_id) or req

    if updated.resolved_by_slack_id != actor_slack_id:
        _update_approver_messages(
            client,
            updated,
            "approve" if updated.status in ("approved", "posted") else "deny",
            already_resolved=True,
        )
        return {
            "ok": True,
            "already_resolved": True,
            "status": updated.status,
            "request": updated,
        }

    channel_post_channel_id: str | None = None
    channel_post_ts: str | None = None
    if decision == "approve":
        try:
            updated = await _finish_approved_request(client, db, updated)
            channel_post_channel_id = updated.channel_post_channel_id
            channel_post_ts = updated.channel_post_ts
        except SlackApiError as exc:
            logger.exception(
                "access_request_channel_post_failed",
                request_id=request_id,
                error=str(exc),
            )
            reverted = await db.revert_approved_pending_post(
                request_id,
                resolved_by_slack_id=actor_slack_id,
            )
            if reverted is not None and reverted.status == "pending":
                updated = reverted
            return {"ok": False, "error": "slack_post_failed", "status_code": 502}
    else:
        _update_approver_messages(client, updated, decision, already_resolved=False)
        _notify_requester(client, updated, decision)

    logger.info(
        "access_request_resolved",
        request_id=request_id,
        decision=decision,
        actor=actor_slack_id,
        status=updated.status,
    )
    return {
        "ok": True,
        "already_resolved": False,
        "status": updated.status,
        "request": updated,
        "channel_post_channel_id": channel_post_channel_id,
        "channel_post_ts": channel_post_ts,
    }


async def grant_access_request(
    *,
    request_id: str,
    actor_slack_id: str,
    store: AccessRequestStore | None = None,
) -> dict:
    """Mark a posted request as granted and notify the requester in their thread."""
    allowed = parse_grantor_user_ids()
    if allowed and actor_slack_id not in allowed:
        return {"ok": False, "error": "forbidden", "status_code": 403}

    db = store or get_access_request_store()
    req = await db.get(request_id)
    if req is None:
        return {"ok": False, "error": "not_found", "status_code": 404}

    client = _slack_client()
    iam_mentions = settings.ACCESS_REQUEST_IAM_MENTIONS.strip()

    if req.status == "granted":
        _update_channel_post_after_grant(
            client,
            req,
            iam_mentions=iam_mentions,
            already_granted=True,
        )
        return {
            "ok": True,
            "already_granted": True,
            "status": req.status,
            "request": req,
        }

    # Atomic claim: only the winner (won=True) may notify the requester.
    updated, won = await db.mark_granted(request_id, granted_by_slack_id=actor_slack_id)
    if updated is None:
        return {"ok": False, "error": "not_found", "status_code": 404}

    if won:
        _notify_requester_access_granted(client, updated)
        _update_channel_post_after_grant(
            client,
            updated,
            iam_mentions=iam_mentions,
            already_granted=False,
        )
        logger.info(
            "access_request_granted",
            request_id=request_id,
            actor=actor_slack_id,
            already_granted=False,
        )
        return {
            "ok": True,
            "already_granted": False,
            "status": updated.status,
            "request": updated,
        }

    if updated.status == "granted":
        _update_channel_post_after_grant(
            client,
            updated,
            iam_mentions=iam_mentions,
            already_granted=True,
        )
        logger.info(
            "access_request_granted",
            request_id=request_id,
            actor=actor_slack_id,
            already_granted=True,
        )
        return {
            "ok": True,
            "already_granted": True,
            "status": updated.status,
            "request": updated,
        }

    return {
        "ok": False,
        "error": "not_ready",
        "status_code": 409,
        "status": updated.status,
    }


def _update_channel_post_after_grant(
    client: WebClient,
    req: PendingAccessRequest,
    *,
    iam_mentions: str,
    already_granted: bool,
) -> None:
    if not req.channel_post_channel_id or not req.channel_post_ts:
        return
    blocks = channel_post_blocks_after_grant(
        req,
        iam_mentions=iam_mentions,
        already_granted=already_granted,
    )
    text = channel_post_text_after_grant(already_granted=already_granted)
    try:
        client.chat_update(
            channel=req.channel_post_channel_id,
            ts=req.channel_post_ts,
            text=text,
            blocks=blocks,
        )
    except SlackApiError as exc:
        logger.warning(
            "access_request_channel_post_grant_update_failed",
            request_id=req.id,
            error=str(exc),
        )


def _notify_requester_access_granted(
    client: WebClient,
    req: PendingAccessRequest,
) -> None:
    if not req.requester_channel_id:
        return
    level = "write" if req.access_level == "write" else "read-only"
    msg = (
        f"<@{req.requester_slack_id}> Your Conductor access request for "
        f"{req.requestee} ({level} access) has been granted. "
        "You should now have access."
    )
    kwargs: dict = {"channel": req.requester_channel_id, "text": msg}
    if req.requester_thread_ts:
        kwargs["thread_ts"] = req.requester_thread_ts
    try:
        client.chat_postMessage(**kwargs)
    except SlackApiError as exc:
        logger.warning(
            "access_request_requester_grant_notify_failed",
            request_id=req.id,
            error=str(exc),
        )


def _update_approver_messages(
    client: WebClient,
    req: PendingAccessRequest,
    decision: str,
    *,
    already_resolved: bool,
) -> None:
    blocks = resolved_blocks_for_decision(decision, already_resolved=already_resolved)
    text = resolved_text_for_decision(decision, already_resolved=already_resolved)
    failed = 0
    attempted = 0
    for ref in req.approval_messages:
        if not ref.dm_channel_id or not ref.message_ts:
            continue
        attempted += 1
        try:
            client.chat_update(
                channel=ref.dm_channel_id,
                ts=ref.message_ts,
                text=text,
                blocks=blocks,
            )
        except SlackApiError as exc:
            failed += 1
            logger.warning(
                "access_request_approver_dm_update_failed",
                request_id=req.id,
                message_ts=ref.message_ts,
                error=str(exc),
            )
    if failed:
        logger.warning(
            "access_request_approver_dm_update_summary",
            request_id=req.id,
            attempted=attempted,
            failed=failed,
        )


_CREATE_FAILED_APPROVER_BLOCKS = [
    {
        "type": "context",
        "elements": [
            {
                "type": "mrkdwn",
                "text": (
                    "_This access request could not be saved. "
                    "Please ignore the Approve/Deny buttons above._"
                ),
            }
        ],
    }
]


def _notify_approvers_create_failed(
    client: WebClient,
    approval_messages: list[ApprovalMessageRef],
    *,
    requestee: str,
) -> None:
    text = (
        f"Conductor access request for {requestee} could not be saved — "
        "please ignore the buttons above."
    )
    for ref in approval_messages:
        if not ref.dm_channel_id or not ref.message_ts:
            continue
        try:
            client.chat_update(
                channel=ref.dm_channel_id,
                ts=ref.message_ts,
                text=text,
                blocks=_CREATE_FAILED_APPROVER_BLOCKS,
            )
        except SlackApiError as exc:
            logger.warning(
                "access_request_approver_create_failed_notify_failed",
                message_ts=ref.message_ts,
                error=str(exc),
            )


def _notify_requester_create_failed(
    client: WebClient,
    *,
    requester_slack_id: str,
    requester_channel_id: str | None,
    requester_thread_ts: str | None,
    requestee: str,
) -> None:
    if not requester_channel_id:
        return
    msg = (
        f"<@{requester_slack_id}> Your Conductor access request for {requestee} could not "
        "be saved. Please try again or contact support if this persists."
    )
    kwargs: dict = {"channel": requester_channel_id, "text": msg}
    if requester_thread_ts:
        kwargs["thread_ts"] = requester_thread_ts
    try:
        client.chat_postMessage(**kwargs)
    except SlackApiError as exc:
        logger.warning(
            "access_request_requester_create_failed_notify_failed",
            requester_slack_id=requester_slack_id,
            error=str(exc),
        )


def _notify_requester(
    client: WebClient,
    req: PendingAccessRequest,
    decision: str,
) -> None:
    if not req.requester_channel_id:
        return
    if decision == "approve":
        level = "write" if req.access_level == "write" else "read-only"
        channel_id = settings.SLACK_ANNOUNCE_ACCESS_REQUEST_CHANNEL_ID.strip()
        if channel_id:
            msg = (
                f"<@{req.requester_slack_id}> Your Conductor access request for "
                f"{req.requestee} ({level} access) was approved and posted to "
                f"<#{channel_id}> for IAM."
            )
        else:
            msg = (
                f"<@{req.requester_slack_id}> Your Conductor access request for "
                f"{req.requestee} ({level} access) was approved."
            )
    else:
        msg = (
            f"<@{req.requester_slack_id}> Your Conductor access request for "
            f"{req.requestee} was denied."
        )
    kwargs: dict = {"channel": req.requester_channel_id, "text": msg}
    if req.requester_thread_ts:
        kwargs["thread_ts"] = req.requester_thread_ts
    try:
        client.chat_postMessage(**kwargs)
    except SlackApiError as exc:
        logger.warning(
            "access_request_requester_notify_failed",
            request_id=req.id,
            error=str(exc),
        )
