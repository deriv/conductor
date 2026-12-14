"""Helpers for resolving the authorization context on /run_sse endpoints.

Three sources of truth are tried in order:
1. HMAC-signed ``authContext`` body field (Slack → ADK hop, with signature).
   The payload must have been produced by ``slack_app.auth_security.sign_auth_data``.
   Validated with constant-time comparison; expired/tampered tokens are rejected.
1b. Unsigned ``authContext`` body field when the request carries a valid
    ``X-Internal-Service-Token``.  The Slack bot strips HMAC fields after
    local validation (nonce consumed), so the forwarded payload has no
    ``signature``.  The internal service token authenticates the caller as a
    trusted internal service that has already verified Okta group membership.
2. Cloudflare Access JWT (CF_Authorization header / cookie).
   Groups are read from the ``custom.group`` claim and checked against
   ``OKTA_WRITE_GROUP`` / ``OKTA_READ_GROUP`` in settings.

Fail-closed policy
------------------
All error paths — including JWT decode exceptions, missing tokens, and
absence of a recognised Okta group — return ``access_level="none"``.
Callers **must** reject requests where the returned access_level is ``"none"``.
Read access is never granted silently on failure.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request

from src.logging import get_logger

from ..auth import get_cloudflare_validator
from ..auth.internal_token import request_has_valid_internal_token
from ..config import settings

logger = get_logger(__name__)

# Sentinel values returned when no auth can be established
_DENY_ACCESS_LEVEL = "none"
_DENY_ALLOWED_AGENTS: list[str] = []


def derive_auth_context_from_request(
    request: Request,
    body: dict[str, Any],
) -> tuple[str, str, str | list[str]]:
    """Return *(user_email, access_level, allowed_agents)* for a /run_sse call.

    Tries (in order):
    1. Validate HMAC-signed ``authContext`` in *body* (Slack → ADK path).
    2. Decode Cloudflare Access JWT and inspect Okta group claims (browser path).
    3. Fall back to the email already set on ``request.state`` with deny-level access.

    The caller must still gate on the returned ``access_level`` — a value of
    ``"none"`` should be treated as a hard rejection.
    """
    # ── Attempt 1: HMAC-signed authContext ──────────────────────────────────
    auth_context = body.get("authContext")
    if auth_context and isinstance(auth_context, dict):
        if "signature" in auth_context:
            # A signature field is present — validate it. Never fall through to
            # the JWT path when a signature was attempted, even if it is invalid,
            # to prevent attackers from stripping the field to bypass validation.
            if not settings.SLACK_AUTH_SECRET_KEY:
                logger.error(
                    "[auth_context] SLACK_AUTH_SECRET_KEY not configured — "
                    "cannot validate signed authContext"
                )
                return (
                    _email_from_state(request),
                    _DENY_ACCESS_LEVEL,
                    _DENY_ALLOWED_AGENTS,
                )
            try:
                from slack_app.auth_security import validate_auth_data

                validated = validate_auth_data(auth_context)
                user_email = validated["user_email"]
                access_level = validated["access_level"]
                allowed_agents = validated["allowed_agents"]
                logger.info(
                    "[auth_context] Resolved via HMAC-signed authContext "
                    f"access={access_level}"
                )
                return user_email, access_level, allowed_agents
            except Exception as exc:
                logger.warning(
                    "auth_context_signed_authcontext_validation_failed_rejecting",
                    error=exc,
                )
                return (
                    _email_from_state(request),
                    _DENY_ACCESS_LEVEL,
                    _DENY_ALLOWED_AGENTS,
                )

    # ── Attempt 1b: Unsigned authContext from a trusted internal caller ──────
    # The Slack bot strips HMAC fields before forwarding authContext to ADK
    # (validate_auth_data consumes the nonce, then returns only the core fields).
    # When the request is authenticated via X-Internal-Service-Token we can
    # trust the body fields directly — the shared secret already proves the
    # caller is the Slack service, which has already verified Okta group
    # membership.  Allowlist access_level to guard against value injection.
    if (
        auth_context
        and isinstance(auth_context, dict)
        and request_has_valid_internal_token(request)
    ):
        raw_level = auth_context.get("access_level", "read")
        if raw_level == "access_request":
            access_level = "access_request"
            allowed_agents = auth_context.get("allowed_agents", ["slack_orchestrator"])
        elif raw_level in ("write", "read"):
            access_level = raw_level
            allowed_agents = auth_context.get(
                "allowed_agents", settings.okta_read_only_agents_list
            )
        else:
            # Unknown access_level — clamp to read and ignore the claimed allowed_agents
            access_level = "read"
            allowed_agents = settings.okta_read_only_agents_list
        user_email = auth_context.get("user_email") or _email_from_state(request)
        logger.info(
            "[auth_context] Resolved via internal service token + authContext "
            f"access={access_level}"
        )
        return user_email, access_level, allowed_agents

    # ── Attempt 2: Cloudflare Access JWT ────────────────────────────────────
    user_email = _email_from_state(request)
    cf_authorization = _get_cf_token(request)
    if cf_authorization:
        access_level, allowed_agents = _derive_from_jwt(cf_authorization)
        logger.info(
            "auth_context_resolved_via_cf_jwt_access", access_level=access_level
        )
        return user_email, access_level, allowed_agents

    # ── Fallback: no valid auth path resolved — deny access ─────────────────
    # Fail closed: never grant access when no signed authContext, no internal
    # token, and no Cloudflare JWT are present.
    logger.warning("auth_context_no_jwt_signed_authcontext_denying_access")
    return user_email, _DENY_ACCESS_LEVEL, _DENY_ALLOWED_AGENTS


# ── Internal helpers ─────────────────────────────────────────────────────────


def _email_from_state(request: Request) -> str:
    return getattr(request.state, "user_email", "unknown")


def _get_cf_token(request: Request) -> str | None:
    token = (
        request.headers.get("cf_authorization")
        or request.headers.get("CF_Authorization")
        or request.headers.get("cf-authorization")
    )
    if not token and request.cookies:
        token = request.cookies.get("CF_Authorization")
    return token


def _derive_from_jwt(cf_authorization: str) -> tuple[str, str | list[str]]:
    """Return (access_level, allowed_agents) from a Cloudflare Access JWT."""
    try:
        auth_validator = get_cloudflare_validator()
        payload = auth_validator.decode_token_payload(cf_authorization)
        custom_claims = payload.get("custom", {})
        user_groups = custom_claims.get("group", [])

        if settings.OKTA_WRITE_GROUP and settings.OKTA_WRITE_GROUP in user_groups:
            return "write", "all"
        if settings.OKTA_READ_GROUP and settings.OKTA_READ_GROUP in user_groups:
            return "read", settings.okta_read_only_agents_list
        # Authenticated but not in any authorised group
        return _DENY_ACCESS_LEVEL, _DENY_ALLOWED_AGENTS
    except Exception as exc:
        # Fail closed: any JWT decode failure (malformed token, JWKS fetch
        # error, library exception) must deny access rather than silently
        # grant read privileges.
        logger.warning("auth_context_jwt_decode_failed_denying_access", error=exc)
        return _DENY_ACCESS_LEVEL, _DENY_ALLOWED_AGENTS
