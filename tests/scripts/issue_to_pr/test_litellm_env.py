"""Tests for LiteLLM env mapping in the issue-to-PR runner."""

from __future__ import annotations

import os

from src.utils.issue_to_pr_litellm_env import apply_litellm_env_for_adk


def test_apply_litellm_env_maps_to_openai(monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("LITELLM_API_KEY", "sk-litellm-test")
    monkeypatch.setenv("LITELLM_BASE_URL", "https://litellm.example/v1")

    apply_litellm_env_for_adk()

    assert os.environ["OPENAI_API_KEY"] == "sk-litellm-test"
    assert os.environ["OPENAI_BASE_URL"] == "https://litellm.example/v1"


def test_apply_litellm_env_does_not_override_existing_openai(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "existing-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://existing.example/v1")
    monkeypatch.setenv("LITELLM_API_KEY", "sk-litellm-test")
    monkeypatch.setenv("LITELLM_BASE_URL", "https://litellm.example/v1")

    apply_litellm_env_for_adk()

    assert os.environ["OPENAI_API_KEY"] == "existing-key"
    assert os.environ["OPENAI_BASE_URL"] == "https://existing.example/v1"
