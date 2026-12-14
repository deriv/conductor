"""Callbacks for the Web Quality Automation Engineer."""

from .artifact_management import (
    load_screenshot_artifacts,
    save_screenshot_artifact,
)
from .browser_session_cleanup import cleanup_browser_session
from .context_compression import handle_context_length
from .cost_tracking import (
    compute_turn_cost,
    track_session_cost_after_model,
)
from .credential_memory import (
    _CREDS_BLOCK_FOOTER,
    _CREDS_BLOCK_HEADER,
    _MEMORY_ACK_TEXT,
    _MEMORY_BLOCK_SENTINEL,
    _PROC_BLOCK_FOOTER,
    _PROC_BLOCK_HEADER,
    extract_and_save_credentials,
    inject_credentials_into_context,
)
from .error_handling import handle_mcp_errors

__all__ = [
    "cleanup_browser_session",
    "compute_turn_cost",
    "extract_and_save_credentials",
    "handle_context_length",
    "handle_mcp_errors",
    "inject_credentials_into_context",
    "load_screenshot_artifacts",
    "save_screenshot_artifact",
    "track_session_cost_after_model",
    "_CREDS_BLOCK_FOOTER",
    "_CREDS_BLOCK_HEADER",
    "_MEMORY_ACK_TEXT",
    "_MEMORY_BLOCK_SENTINEL",
    "_PROC_BLOCK_FOOTER",
    "_PROC_BLOCK_HEADER",
]
