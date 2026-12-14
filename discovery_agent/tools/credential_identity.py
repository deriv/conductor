"""Privacy-preserving identity helpers for partner-portal test accounts."""

import hashlib

from google.adk.tools.tool_context import ToolContext

from src.logging import get_logger

from ..memory_storage import get_credentials as _get_credentials_direct

logger = get_logger(__name__)

_AGENT_JOURNEY_IDENTITY_EMAIL_KEYS = frozenset(
    {
        "test_client_email",
        "partner_email",
    }
)


def get_credential_sha256(key: str, tool_context: ToolContext) -> dict:
    """Return an identity digest for one approved partner-portal email key.

    The credential value is resolved inside this tool and is never returned or
    logged. This gives the evidence manifest its required account binding
    without placing an email address in a shell command or generated artifact.
    """
    del tool_context
    normalized = (key or "").strip()
    if normalized not in _AGENT_JOURNEY_IDENTITY_EMAIL_KEYS:
        return {
            "error": "unsupported_identity_key",
            "key": normalized,
            "message": "Only approved partner-portal identity email keys may be hashed.",
        }

    credentials = _get_credentials_direct()
    value = credentials.get(normalized)
    if not isinstance(value, str) or not value:
        return {
            "error": "not_found",
            "key": normalized,
            "message": f"No stored credential with key '{normalized}'.",
        }

    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    logger.info("credentialmemory_identity_digest", key=normalized)
    return {"key": normalized, "sha256": digest}
