"""Callbacks for handling errors in the Release Automation agent."""

from src.callbacks.context_manager import make_handle_mcp_errors

from ..config.settings import settings

handle_mcp_errors = make_handle_mcp_errors(
    max_token_length=settings.MAX_TOKEN_LENGTH,
)
