"""Configuration validation for Business Rules Agent.

This module re-exports the centralized validation from src.config.validation.
"""

from src.config.validation import validate_adk_url_security

__all__ = ["validate_adk_url_security"]
