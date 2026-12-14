"""Tests for security reviewer prompt placeholders and CI mode block."""

import os
import re
from pathlib import Path
from unittest.mock import patch

from src.config.settings import settings

_KNOWN_BUILDER_PLACEHOLDERS = {
    "CI_MODE_BLOCK",
    "GITHUB_USERNAME",
    "SECURITY_REVIEW_AUTOMATION_DOCS_URL",
}


def test_agent_prompt_uses_correct_placeholders() -> None:
    """Prompt template must use the security-specific placeholder names."""
    prompt_text = (
        Path(__file__).resolve().parents[2]
        / "security_reviewer/prompts/agent_prompt.yaml"
    ).read_text(encoding="utf-8")
    assert "{SECURITY_REVIEW_AUTOMATION_DOCS_URL}" in prompt_text
    assert "{CI_MODE_BLOCK}" in prompt_text
    assert "{GITHUB_USERNAME}" in prompt_text


def test_agent_prompt_has_no_adk_session_state_placeholders() -> None:
    """Literal braces must not look like ADK session-state vars after builder.

    ADK inject_session_state raises KeyError for {identifier} when the session
    has no matching state key (seen in CI as Context variable not found: pr_number).
    """
    prompt_text = (
        Path(__file__).resolve().parents[2]
        / "security_reviewer/prompts/agent_prompt.yaml"
    ).read_text(encoding="utf-8")
    identifiers = set(re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", prompt_text))
    unexpected = identifiers - _KNOWN_BUILDER_PLACEHOLDERS
    assert not unexpected, f"ADK would treat as session state: {sorted(unexpected)}"


def test_agent_prompt_has_preflight_dedup_section() -> None:
    """Prompt must include pre-flight already-reviewed dedup logic."""
    prompt_text = (
        Path(__file__).resolve().parents[2]
        / "security_reviewer/prompts/agent_prompt.yaml"
    ).read_text(encoding="utf-8")
    assert "Pre-Flight" in prompt_text or "pre-flight" in prompt_text.lower()
    assert (
        "already reviewed" in prompt_text.lower()
        or "already_reviewed" in prompt_text.lower()
        or "get_pull_request_comments" in prompt_text
    )


def test_settings_defines_security_review_automation_docs_url() -> None:
    """Docs URL is either empty (unconfigured) or a valid https URL."""
    url = settings.SECURITY_REVIEW_AUTOMATION_DOCS_URL
    assert url == "" or url.startswith("https://")  # nosec


def test_build_instruction_injects_ci_block_in_ci_mode() -> None:
    """_build_instruction injects CI mode block when env var is set."""
    with patch.dict(os.environ, {"SECURITY_REVIEWER_CI_MODE": "true"}):
        from security_reviewer.agent import _CI_MODE_INSTRUCTION, _build_instruction

        result = _build_instruction("{CI_MODE_BLOCK}")
        assert _CI_MODE_INSTRUCTION in result


def test_build_instruction_no_ci_block_outside_ci_mode() -> None:
    """_build_instruction leaves no CI block when env var is absent."""
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("SECURITY_REVIEWER_CI_MODE", None)
        from security_reviewer.agent import _build_instruction

        result = _build_instruction("{CI_MODE_BLOCK}")
        assert result.strip() == ""


def test_autofix_mode_forces_a_fresh_structured_review() -> None:
    with patch.dict(
        os.environ,
        {
            "SECURITY_REVIEWER_CI_MODE": "true",
            "SECURITY_REVIEW_AUTOFIX_MODE": "true",
        },
    ):
        from security_reviewer.agent import _build_instruction

        result = _build_instruction("{CI_MODE_BLOCK}")
    assert "fresh full security review" in result
    assert "structured verdict" in result


def test_build_instruction_leaves_no_adk_session_identifiers() -> None:
    """Built instruction must not retain {identifier} for ADK session injection."""
    prompt_text = (
        Path(__file__).resolve().parents[2]
        / "security_reviewer/prompts/agent_prompt.yaml"
    ).read_text(encoding="utf-8")
    # Extract agent_instruction block the same way the yaml loader would expose it:
    # use the full file text as stand-in; builder only replaces known tokens.
    with patch.dict(os.environ, {"SECURITY_REVIEWER_CI_MODE": "true"}):
        from security_reviewer.agent import _build_instruction

        result = _build_instruction(prompt_text)
    leftover = set(re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", result))
    assert not leftover, f"Would crash ADK inject_session_state: {sorted(leftover)}"


def test_interactive_security_reviewer_cannot_post_without_confirmation() -> None:
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from google.genai import types

    from security_reviewer.agent import _build_callbacks
    from src.callbacks.write_confirmation import CONFIRMATION_REQUIRED

    tool = MagicMock()
    tool.name = "add_pull_request_comment"
    ctx = MagicMock()
    ctx.state = {}
    ctx.session = SimpleNamespace(
        events=[
            SimpleNamespace(
                author="user",
                content=types.Content(
                    role="user", parts=[types.Part(text="scan PR 5 and post, yes")]
                ),
            )
        ]
    )
    env = {k: v for k, v in os.environ.items() if k != "SECURITY_REVIEWER_CI_MODE"}
    with patch.dict(os.environ, env, clear=True):
        callback = _build_callbacks(unattended_ci=False).before_tool_callback
        result = asyncio.run(callback(tool, {}, ctx))
    assert result["error"] == CONFIRMATION_REQUIRED


def test_security_reviewer_ci_mode_bypasses_gate() -> None:
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from security_reviewer.agent import _is_ci_mode
    from src.callbacks.write_confirmation import make_review_posting_gate

    tool = MagicMock()
    tool.name = "review_pull_request"
    ctx = MagicMock()
    ctx.state = {}
    ctx.session = SimpleNamespace(events=[])
    with patch.dict(os.environ, {"SECURITY_REVIEWER_CI_MODE": "true"}):
        assert make_review_posting_gate(ci_mode=_is_ci_mode)(tool, {}, ctx) is None
