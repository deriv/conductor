"""Map GitHub Actions LiteLLM env vars to OPENAI_* for ADK agents."""

from __future__ import annotations

import os


def apply_litellm_env_for_adk() -> None:
    """Map ``LITELLM_API_KEY`` / ``LITELLM_BASE_URL`` to ADK ``OPENAI_*`` env vars."""
    litellm_key = os.getenv("LITELLM_API_KEY")
    litellm_base = os.getenv("LITELLM_BASE_URL")
    if litellm_key:
        os.environ.setdefault("OPENAI_API_KEY", litellm_key)
    if litellm_base:
        os.environ.setdefault("OPENAI_BASE_URL", litellm_base)
