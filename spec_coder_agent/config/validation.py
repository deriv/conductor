"""Configuration validation for Spec-based Coder Agent.

Re-exports the centralized ADK URL security check used by other write agents.
"""

from src.config.validation import validate_adk_url_security

__all__ = ["validate_adk_url_security"]
