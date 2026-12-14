"""Pre-create checks for Conductor access requests."""

from __future__ import annotations

from slack_sdk import WebClient

from src.access_request.okta_access import (
    ensure_not_duplicate_access_request,
    resolve_requestee_email,
    try_resolve_requestee_email,
)
from src.access_request.store import AccessRequestStore
from src.config.settings import settings


async def verify_new_access_request(
    *,
    requestee_display: str,
    requestee_slack_id: str | None,
    access_level: str,
    slack_client: WebClient,
    store: AccessRequestStore,
) -> None:
    """Raise ValueError/RuntimeError when the request should not be created."""
    email: str | None = None
    if settings.OKTA_DOMAIN and settings.OKTA_API_TOKEN:
        try:
            email = resolve_requestee_email(
                requestee_display, requestee_slack_id, client=slack_client
            )
        except ValueError:
            raise ValueError(
                f"Cannot submit an access request for {requestee_display}: their "
                "Slack account has no email address linked. Ask them to add an email "
                "to their Slack profile, or provide their email address directly."
            )
        ensure_not_duplicate_access_request(email, access_level)
    elif requestee_slack_id:
        email = try_resolve_requestee_email(
            requestee_display, requestee_slack_id, client=slack_client
        )

    existing = await store.find_pending_duplicate(
        access_level=access_level,
        requestee_slack_id=requestee_slack_id,
        requestee_display=requestee_display,
        requestee_email=email,
    )
    if existing is None:
        return

    who = email or requestee_display
    raise ValueError(
        f"A pending {access_level} Conductor access request already exists for {who} "
        f"(id: `{existing.id}`). Wait for approval or denial before submitting again."
    )
