"""Website builder re-exports shared ADK URL security validation."""

from spec_coder_agent.config.validation import validate_adk_url_security
from src.config.validation import validate_adk_url_security as shared


def test_validate_adk_url_security_is_shared_implementation() -> None:
    """Startup hook must use the real shared check, not a no-op stub."""
    assert validate_adk_url_security is shared
