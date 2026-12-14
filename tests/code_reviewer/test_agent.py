"""Tests for code reviewer prompt settings placeholders."""

import os
from pathlib import Path
from unittest.mock import patch

from src.config.settings import settings


def test_agent_prompt_uses_docs_url_placeholder_not_hardcoded_url() -> None:
    """Prompt template should reference settings via placeholder."""
    prompt_text = (
        Path(__file__).resolve().parents[2] / "code_reviewer/prompts/agent_prompt.yaml"
    ).read_text(encoding="utf-8")
    assert "{CODE_REVIEW_AUTOMATION_DOCS_URL}" in prompt_text
    assert "{CI_MODE_BLOCK}" in prompt_text
    assert "github.com/your-org/conductor/blob" not in prompt_text


def test_settings_defines_code_review_automation_docs_url() -> None:
    """Docs URL is either empty (unconfigured) or a valid https URL."""
    url = settings.CODE_REVIEW_AUTOMATION_DOCS_URL
    assert url == "" or url.startswith("https://")  # nosec


def test_autofix_mode_forces_a_fresh_structured_review() -> None:
    with patch.dict(
        os.environ,
        {
            "CODE_REVIEWER_CI_MODE": "true",
            "CODE_REVIEW_AUTOFIX_MODE": "true",
        },
    ):
        from code_reviewer.agent import _build_instruction

        result = _build_instruction("{CI_MODE_BLOCK}")
    assert "fresh full review" in result
    assert "structured verdict" in result


def _review_tool_context(user_text: str):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from google.genai import types

    ctx = MagicMock()
    ctx.state = {}
    ctx.session = SimpleNamespace(
        events=[
            SimpleNamespace(
                author="user",
                content=types.Content(role="user", parts=[types.Part(text=user_text)]),
            )
        ]
    )
    return ctx


def _review_tool():
    from unittest.mock import MagicMock

    tool = MagicMock()
    tool.name = "review_pull_request"
    return tool


def test_interactive_code_reviewer_cannot_post_without_confirmation() -> None:
    import asyncio

    from code_reviewer.agent import _build_callbacks
    from src.callbacks.write_confirmation import CONFIRMATION_REQUIRED

    env = {k: v for k, v in os.environ.items() if k != "CODE_REVIEWER_CI_MODE"}
    with patch.dict(os.environ, env, clear=True):
        callback = _build_callbacks(unattended_ci=False).before_tool_callback
        result = asyncio.run(
            callback(
                _review_tool(),
                {"review_action": "approve"},
                _review_tool_context("review PR 5 and approve it"),
            )
        )
    assert result["error"] == CONFIRMATION_REQUIRED


def test_ci_code_reviewer_gate_is_bypassed() -> None:
    from code_reviewer.agent import _is_ci_mode
    from src.callbacks.write_confirmation import make_review_posting_gate

    ctx = _review_tool_context("review PR 5")
    with patch.dict(os.environ, {"CODE_REVIEWER_CI_MODE": "true"}):
        gate = make_review_posting_gate(ci_mode=_is_ci_mode)
        assert gate(_review_tool(), {}, ctx) is None
    unattended_gate = make_review_posting_gate(
        ci_mode=lambda: False, unattended_ci=True
    )
    assert unattended_gate(_review_tool(), {}, ctx) is None


def test_prompt_no_longer_tells_reviewer_to_approve() -> None:
    prompt_text = (
        Path(__file__).resolve().parents[2] / "code_reviewer/prompts/agent_prompt.yaml"
    ).read_text(encoding="utf-8")
    assert "or `APPROVE` (score >= 8)" not in prompt_text
    assert "CONFIRMATION_REQUIRED" in prompt_text
