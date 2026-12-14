"""Okta lookups to block duplicate Conductor access requests."""

from __future__ import annotations

import threading

import httpx
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

_okta_client = None
_okta_lock = threading.Lock()


def _okta_configured() -> bool:
    return bool(
        settings.OKTA_DOMAIN
        and settings.OKTA_API_TOKEN
        and settings.OKTA_READ_GROUP
        and settings.OKTA_WRITE_GROUP
    )


def init_okta_client() -> None:
    """Create the process-global Okta client (call once from app lifespan)."""
    global _okta_client  # noqa: PLW0603
    if _okta_client is not None or not _okta_configured():
        return
    with _okta_lock:
        if _okta_client is not None or not _okta_configured():
            return
        from slack_app.clients.okta_client import OktaClient

        _okta_client = OktaClient(
            okta_domain=settings.OKTA_DOMAIN,
            okta_api_token=settings.OKTA_API_TOKEN,
            rate_limit_max_requests=settings.OKTA_RATE_LIMIT_MAX_REQUESTS,
            rate_limit_window=settings.OKTA_RATE_LIMIT_WINDOW,
        )


def _get_okta_client():
    if _okta_client is None:
        init_okta_client()
    if _okta_client is None:
        raise RuntimeError("Okta is not configured")
    return _okta_client


def conductor_access_level_from_okta_groups(groups: list[str]) -> str | None:
    """Map Okta group membership to Conductor access level."""
    if settings.OKTA_WRITE_GROUP in groups:
        return "write"
    if settings.OKTA_READ_GROUP in groups:
        return "read"
    return None


def get_requestee_conductor_access_level(email: str) -> str | None:
    """Return ``read``, ``write``, or ``None`` from Okta group membership."""
    if not _okta_configured():
        return None
    groups = _get_okta_client().get_user_groups_by_email(email)
    return conductor_access_level_from_okta_groups(groups or [])


def ensure_not_duplicate_access_request(email: str, requested_level: str) -> None:
    """Raise ValueError if the requestee already has the requested access level."""
    if not _okta_configured():
        return
    try:
        current = get_requestee_conductor_access_level(email)
    except (httpx.HTTPStatusError, httpx.RequestError) as exc:
        logger.warning(
            "access_request_okta_lookup_failed",
            email=email,
            error=str(exc),
        )
        raise RuntimeError(
            "Failed to verify current Conductor access with Okta. Please try again later."
        ) from exc
    if current != requested_level:
        return
    group = (
        settings.OKTA_WRITE_GROUP
        if requested_level == "write"
        else settings.OKTA_READ_GROUP
    )
    raise ValueError(
        f"{email} already has {requested_level} Conductor access "
        f"(member of '{group}'). No access request is needed."
    )


def _email_from_slack_user(
    client: WebClient,
    slack_id: str,
) -> str | None:
    try:
        info = client.users_info(user=slack_id)
        email = (info.get("user") or {}).get("profile", {}).get("email")
        if email:
            return email
    except SlackApiError as exc:
        logger.warning(
            "access_request_slack_email_lookup_failed",
            slack_id=slack_id,
            error=str(exc),
        )
    return None


def try_resolve_requestee_email(
    requestee_display: str,
    requestee_slack_id: str | None,
    *,
    client: WebClient,
) -> str | None:
    """Best-effort email resolution for duplicate pending-request checks."""
    text = (requestee_display or "").strip()
    if text and "@" in text and not text.startswith("<@"):
        return text

    slack_id = (requestee_slack_id or "").strip()
    if not slack_id:
        return None
    return _email_from_slack_user(client, slack_id)


def resolve_requestee_email(
    requestee_display: str,
    requestee_slack_id: str | None,
    *,
    client: WebClient,
) -> str:
    """Resolve requestee to an email for Okta lookup."""
    email = try_resolve_requestee_email(
        requestee_display, requestee_slack_id, client=client
    )
    if email:
        return email

    raise ValueError(
        "Could not resolve requestee email for Okta lookup. "
        "Use a Slack @mention with a linked email or provide an email address."
    )
