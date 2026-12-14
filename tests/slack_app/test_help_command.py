"""Tests for the Conductor help slash command."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from src.config.settings import settings

_ROOT = Path(__file__).resolve().parents[2]
_help_spec = importlib.util.spec_from_file_location(
    "conductor_help_command",
    _ROOT / "slack_app" / "listeners" / "commands" / "help.py",
)
help_module = importlib.util.module_from_spec(_help_spec)
assert _help_spec.loader is not None
sys.modules["conductor_help_command"] = help_module
_help_spec.loader.exec_module(help_module)

build_help_blocks = help_module.build_help_blocks
handle_help_command = help_module.handle_help_command


def _rendered_help_text() -> str:
    blocks = build_help_blocks()
    return "\n".join(
        block.get("text", {}).get("text", "")
        for block in blocks
        if block.get("type") in {"header", "section"}
    )


def test_help_blocks_include_command_and_usage() -> None:
    """Build help blocks with the command and key usage hints."""
    rendered_text = _rendered_help_text()

    assert settings.SLACK_HELP_COMMAND in rendered_text
    assert settings.BOT_SLACK_HANDLE in rendered_text
    assert "direct message" in rendered_text
    assert "access level" in rendered_text
    assert "conductor-fix" in rendered_text
    assert "issue to PR" in rendered_text
    assert settings.ISSUE_TO_PR_SHARED_WORKFLOW_DOC_URL in rendered_text
    assert "Issue-to-PR" in rendered_text
    assert "set up automatic issue-to-PR" in rendered_text
    assert "Automatic pull request reviews" in rendered_text
    assert "Code Reviewer" in rendered_text
    assert "step-by-step setup instructions" in rendered_text


def test_help_blocks_include_automation_docs_link_when_configured() -> None:
    """Surface the setup guide link when configured."""
    rendered_text = _rendered_help_text()
    if settings.CODE_REVIEW_AUTOMATION_DOCS_URL.strip():
        assert "Enable automatic code review" in rendered_text


def test_help_blocks_use_plain_language() -> None:
    """Explain capabilities in everyday terms without technical jargon."""
    rendered_text = _rendered_help_text()

    assert "What you can ask" in rendered_text
    assert "Example questions" in rendered_text
    assert "How does the signup process work?" in rendered_text
    assert "orchestration" not in rendered_text.lower()
    assert "cron" not in rendered_text.lower()
    assert "playwright" not in rendered_text.lower()


def test_handle_help_command_acks_ephemeral_response() -> None:
    """Acknowledge the slash command with an ephemeral help response."""
    calls: list[dict] = []

    def ack(payload: dict) -> None:
        calls.append(payload)

    handle_help_command(
        ack,
        command={
            "user_id": "U123",
            "channel_id": "C123",
        },
    )

    assert len(calls) == 1
    payload = calls[0]
    assert payload["response_type"] == "ephemeral"
    assert payload["text"] == "Conductor help"
    assert payload["blocks"] == build_help_blocks()
