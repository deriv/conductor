"""Helpers for validating internal service-to-service auth tokens.

The shared secret ``settings.ADK_INTERNAL_SERVICE_TOKEN`` is used by internal
services (e.g. the Slack bot) to call protected endpoints on the ADK server
over the Docker network without a Cloudflare Access JWT.

A constant-time comparison is required to prevent timing attacks from
leaking the token byte-by-byte.
"""

from __future__ import annotations

import hmac
from typing import TYPE_CHECKING

from ..config import settings

if TYPE_CHECKING:
    from fastapi import Request

INTERNAL_SERVICE_TOKEN_HEADER = "X-Internal-Service-Token"  # nosec B105


def require_internal_service_token_configured(
    context: str, token: str | None = None
) -> None:
    """Raise when the internal service token is not configured."""
    configured_token = settings.ADK_INTERNAL_SERVICE_TOKEN if token is None else token
    if (
        not configured_token
        or not configured_token.strip()
        or configured_token == "replace-with-strong-random-token"  # nosec B105: reject public placeholder
    ):
        raise RuntimeError(
            f"{context}: ADK_INTERNAL_SERVICE_TOKEN must be set for internal "
            "service-to-service authentication."
        )


def validate_internal_service_token(token: str | None) -> bool:
    """Return True when *token* matches ``ADK_INTERNAL_SERVICE_TOKEN``.

    Returns False (denying the bypass) when:
    - ``ADK_INTERNAL_SERVICE_TOKEN`` is unset or empty on the server, or
    - *token* is None or empty.

    Uses :func:`hmac.compare_digest` for constant-time comparison.
    """
    expected = settings.ADK_INTERNAL_SERVICE_TOKEN
    if not expected or not token or expected == "replace-with-strong-random-token":  # nosec B105: reject public placeholder
        return False
    return hmac.compare_digest(token, expected)


def request_has_valid_internal_token(request: Request) -> bool:
    """Return True when *request* carries a valid internal service token header."""
    return validate_internal_service_token(
        request.headers.get(INTERNAL_SERVICE_TOKEN_HEADER, "")
    )
