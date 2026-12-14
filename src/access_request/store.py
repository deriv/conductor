"""Supabase persistence for pending access requests."""

from __future__ import annotations

import threading
from typing import Any

from postgrest.exceptions import APIError as PostgRESTAPIError

from src.access_request.models import ApprovalMessageRef, PendingAccessRequest
from src.config.settings import settings
from src.logging import get_logger
from src.supabase.retry import _execute_with_retry
from supabase import Client, create_client

logger = get_logger(__name__)

_TABLE = "pending_access_requests"


class AccessRequestStore:
    """CRUD for ``pending_access_requests``."""

    def __init__(self) -> None:
        if not settings.CORE_AUTOMATION_SUPABASE_API_KEY:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY is required for access requests."
            )
        self._client: Client = create_client(
            settings.CORE_AUTOMATION_SUPABASE_URL,
            settings.CORE_AUTOMATION_SUPABASE_API_KEY,
        )

    async def create(
        self,
        *,
        request_id: str | None = None,
        requester_slack_id: str,
        requestee: str,
        requestee_slack_id: str | None,
        reason: str | None,
        access_level: str,
        requester_channel_id: str | None,
        requester_thread_ts: str | None,
        approval_messages: list[ApprovalMessageRef],
    ) -> PendingAccessRequest:
        row: dict[str, Any] = {
            "status": "pending",
            "requester_slack_id": requester_slack_id,
            "requestee": requestee,
            "requestee_slack_id": requestee_slack_id,
            "reason": reason or None,
            "access_level": access_level,
            "requester_channel_id": requester_channel_id,
            "requester_thread_ts": requester_thread_ts,
            "approval_messages": [m.to_dict() for m in approval_messages],
        }
        if request_id:
            row["id"] = request_id
        try:
            result = await _execute_with_retry(
                self._client.table(_TABLE).insert(row).execute,
                "create",
            )
        except PostgRESTAPIError as exc:
            if exc.code == "23505":
                raise ValueError(
                    "A pending Conductor access request already exists for this user "
                    "and access level."
                ) from exc
            raise
        data = (result.data or [None])[0]
        if not data:
            raise RuntimeError("insert pending_access_requests returned no row")
        return PendingAccessRequest.from_row(data)

    async def find_pending_duplicate(
        self,
        *,
        access_level: str,
        requestee_slack_id: str | None = None,
        requestee_display: str | None = None,
        requestee_email: str | None = None,
    ) -> PendingAccessRequest | None:
        """Return an existing pending request for the same requestee and level.

        Checks requestee_slack_id first, then falls back to the requestee field
        (email or display label) so the same person can't bypass the duplicate
        check by switching identifiers (e.g. Slack mention → email).
        """
        slack_id = (requestee_slack_id or "").strip()
        display = (requestee_display or "").strip()
        email = (requestee_email or "").strip().lower()

        if not slack_id and not email and not display:
            return None

        if slack_id:
            result = await _execute_with_retry(
                lambda: self._client.table(_TABLE)
                .select("*")
                .eq("status", "pending")
                .eq("access_level", access_level)
                .eq("requestee_slack_id", slack_id)
                .execute(),
                "find_pending_duplicate",
            )
            if result.data:
                return PendingAccessRequest.from_row(result.data[0])

        # Also check by the requestee text field (email or display label).
        # This catches the case where the previous request was submitted via email
        # and the current one via Slack mention, or vice versa.
        identifier = email or display
        if identifier:
            result = await _execute_with_retry(
                lambda: self._client.table(_TABLE)
                .select("*")
                .eq("status", "pending")
                .eq("access_level", access_level)
                .eq("requestee", identifier)
                .execute(),
                "find_pending_duplicate",
            )
            if result.data:
                return PendingAccessRequest.from_row(result.data[0])

        return None

    async def delete_pending(self, request_id: str) -> None:
        """Remove a pending row (e.g. when approver DMs could not be sent)."""
        await _execute_with_retry(
            lambda: self._client.table(_TABLE)
            .delete()
            .eq("id", request_id)
            .eq("status", "pending")
            .execute(),
            "delete_pending",
        )

    async def set_approval_messages(
        self,
        request_id: str,
        approval_messages: list[ApprovalMessageRef],
    ) -> PendingAccessRequest:
        """Persist approver DM references after successful notification."""
        result = await _execute_with_retry(
            lambda: self._client.table(_TABLE)
            .update({"approval_messages": [m.to_dict() for m in approval_messages]})
            .eq("id", request_id)
            .eq("status", "pending")
            .execute(),
            "set_approval_messages",
        )
        rows = result.data or []
        if not rows:
            row = await self.get(request_id)
            if row is None:
                raise RuntimeError(
                    f"pending access request {request_id} not found after DM send"
                )
            return row
        return PendingAccessRequest.from_row(rows[0])

    async def get(self, request_id: str) -> PendingAccessRequest | None:
        result = await _execute_with_retry(
            self._client.table(_TABLE)
            .select("*")
            .eq("id", request_id)
            .limit(1)
            .execute,
            "get",
        )
        rows = result.data or []
        if not rows:
            return None
        return PendingAccessRequest.from_row(rows[0])

    async def resolve_pending(
        self,
        request_id: str,
        *,
        decision: str,
        resolved_by_slack_id: str,
    ) -> PendingAccessRequest | None:
        """Atomically move ``pending`` → ``approved`` or ``denied``."""
        final_status = "approved" if decision == "approve" else "denied"

        from datetime import UTC, datetime

        patch: dict[str, Any] = {
            "status": final_status,
            "resolved_by_slack_id": resolved_by_slack_id,
            "resolved_at": datetime.now(UTC).isoformat(),
        }

        result = await _execute_with_retry(
            lambda: self._client.table(_TABLE)
            .update(patch)
            .eq("id", request_id)
            .eq("status", "pending")
            .execute(),
            "resolve_pending",
        )
        rows = result.data or []
        if not rows:
            return await self.get(request_id)
        return PendingAccessRequest.from_row(rows[0])

    async def find_stuck_approved(
        self,
        *,
        older_than_minutes: int,
    ) -> list[PendingAccessRequest]:
        """Return ``approved`` rows with no channel post older than the cutoff."""
        from datetime import UTC, datetime, timedelta

        cutoff = (datetime.now(UTC) - timedelta(minutes=older_than_minutes)).isoformat()
        result = await _execute_with_retry(
            lambda: self._client.table(_TABLE)
            .select("*")
            .eq("status", "approved")
            .is_("channel_post_ts", "null")
            .lt("resolved_at", cutoff)
            .execute(),
            "find_stuck_approved",
        )
        return [PendingAccessRequest.from_row(row) for row in (result.data or [])]

    async def revert_approved_pending_post(
        self,
        request_id: str,
        *,
        resolved_by_slack_id: str,
    ) -> PendingAccessRequest | None:
        """Revert ``approved`` (no channel post yet) back to ``pending`` for retry."""
        result = await _execute_with_retry(
            lambda: self._client.table(_TABLE)
            .update(
                {
                    "status": "pending",
                    "resolved_by_slack_id": None,
                    "resolved_at": None,
                }
            )
            .eq("id", request_id)
            .eq("status", "approved")
            .eq("resolved_by_slack_id", resolved_by_slack_id)
            .is_("channel_post_ts", "null")
            .execute(),
            "revert_approved_pending_post",
        )
        rows = result.data or []
        if not rows:
            return await self.get(request_id)
        return PendingAccessRequest.from_row(rows[0])

    async def mark_granted(
        self,
        request_id: str,
        *,
        granted_by_slack_id: str,
    ) -> tuple[PendingAccessRequest | None, bool]:
        """Atomically transition ``posted`` → ``granted``.

        Returns ``(row, won)`` where *won* is True only for the caller that
        performed the status transition (used to gate requester notification).
        """
        from datetime import UTC, datetime

        result = await _execute_with_retry(
            lambda: self._client.table(_TABLE)
            .update(
                {
                    "status": "granted",
                    "resolved_by_slack_id": granted_by_slack_id,
                    "resolved_at": datetime.now(UTC).isoformat(),
                }
            )
            .eq("id", request_id)
            .eq("status", "posted")
            .execute(),
            "mark_granted",
        )
        rows = result.data or []
        if rows:
            return PendingAccessRequest.from_row(rows[0]), True
        row = await self.get(request_id)
        return row, False

    async def mark_posted(
        self,
        request_id: str,
        *,
        channel_post_channel_id: str,
        channel_post_ts: str,
    ) -> PendingAccessRequest | None:
        """Transition ``approved`` → ``posted`` after channel announcement."""
        from datetime import UTC, datetime

        result = await _execute_with_retry(
            lambda: self._client.table(_TABLE)
            .update(
                {
                    "status": "posted",
                    "channel_post_channel_id": channel_post_channel_id,
                    "channel_post_ts": channel_post_ts,
                    "resolved_at": datetime.now(UTC).isoformat(),
                }
            )
            .eq("id", request_id)
            .in_("status", ["pending", "approved"])
            .execute(),
            "mark_posted",
        )
        rows = result.data or []
        if not rows:
            return await self.get(request_id)
        return PendingAccessRequest.from_row(rows[0])


_store: AccessRequestStore | None = None
_store_lock = threading.Lock()


def init_access_request_store() -> AccessRequestStore:
    """Create the process-global store (call once from app lifespan)."""
    global _store  # noqa: PLW0603
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = AccessRequestStore()
    return _store


def get_access_request_store() -> AccessRequestStore:
    if _store is None:
        raise RuntimeError(
            "AccessRequestStore is not initialized. "
            "Call init_access_request_store() from the app lifespan hook first."
        )
    return _store
