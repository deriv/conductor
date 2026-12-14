"""Centralized authentication module for all agents and orchestrator.

The Cloudflare JWT validator pulls in ``jwt`` and ``requests`` which are not
installed in the lightweight Slack bot image. Those symbols are therefore
loaded lazily via PEP 562 ``__getattr__`` so that callers which only need the
internal-service-token helpers (no JWT validation) can import this package
without the heavier dependency surface.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .internal_token import (
    INTERNAL_SERVICE_TOKEN_HEADER,
    request_has_valid_internal_token,
    require_internal_service_token_configured,
    validate_internal_service_token,
)

if TYPE_CHECKING:
    from .auth_validator import CloudflareAccessValidator, get_cloudflare_validator

__all__ = [
    "INTERNAL_SERVICE_TOKEN_HEADER",
    "CloudflareAccessValidator",
    "get_cloudflare_validator",
    "request_has_valid_internal_token",
    "require_internal_service_token_configured",
    "validate_internal_service_token",
]

_LAZY_EXPORTS = {"CloudflareAccessValidator", "get_cloudflare_validator"}


def __getattr__(name: str) -> Any:  # noqa: ANN401 - PEP 562 lazy loader returns dynamic attributes
    if name in _LAZY_EXPORTS:
        from . import auth_validator

        return getattr(auth_validator, name)
    raise AttributeError(f"module 'src.auth' has no attribute {name!r}")
