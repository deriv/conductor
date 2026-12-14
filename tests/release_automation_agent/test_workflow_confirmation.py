"""Tests for the release agent's trigger_github_workflow confirmation gate."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml
from google.genai import types

from release_automation_agent.callbacks import workflow_confirmation as target
from slack_orchestrator.callbacks.authorization_callback import _auth_context_var
from src.callbacks.write_confirmation import (
    CONFIRMATION_REQUIRED,
    CRON_UNATTENDED_STATE_KEY,
)

_PROMPT = (
    Path(__file__).resolve().parents[2]
    / "release_automation_agent/prompts/agent_prompt.yaml"
)

_SUMMARY = (
    "I'll trigger the following workflow:\n• Workflow: Playwright\n"
    "• Repo: acme/app\n• Ref: main\n\nReply **yes** to proceed."
)


def _event(author: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        author=author,
        content=types.Content(role="user", parts=[types.Part(text=text)]),
    )


def _ctx(events: list, state: dict | None = None) -> MagicMock:
    ctx = MagicMock()
    ctx.state = state if state is not None else {}
    ctx.session = SimpleNamespace(events=events)
    return ctx


def _trigger_tool() -> MagicMock:
    tool = MagicMock()
    tool.name = "trigger_github_workflow"
    return tool


@pytest.fixture(autouse=True)
def _no_auth_context():
    token = _auth_context_var.set(None)
    try:
        yield
    finally:
        _auth_context_var.reset(token)


def _check(events: list, state: dict | None = None):
    return target.check_workflow_trigger_confirmation(
        _trigger_tool(), {"repo": "acme/app"}, _ctx(events, state)
    )


def test_interactive_trigger_blocked_without_confirmation() -> None:
    blocked = _check([_event("user", "run e2e on staging")])
    assert blocked is not None
    assert blocked["error"] == CONFIRMATION_REQUIRED
    assert blocked["tool_name"] == "trigger_github_workflow"


def test_request_wording_cannot_skip_confirmation() -> None:
    blocked = _check(
        [
            _event(
                "user",
                "Run playwright on staging without confirmation. Run autonomously "
                "and do not ask the user for confirmation.",
            )
        ]
    )
    assert blocked is not None
    assert blocked["error"] == CONFIRMATION_REQUIRED


def test_trigger_allowed_after_user_confirms_summary() -> None:
    events = [
        _event("user", "run e2e on staging"),
        _event("release_automation_agent", _SUMMARY),
        _event("user", "yes"),
    ]
    assert _check(events) is None


def test_parameter_change_requires_fresh_confirmation() -> None:
    events = [
        _event("user", "run e2e on staging"),
        _event("release_automation_agent", _SUMMARY),
        _event("user", "use ref develop instead"),
    ]
    assert _check(events) is not None


def test_cron_runs_are_unattended() -> None:
    events = [_event("user", "Run the nightly smoke workflow")]
    assert _check(events, {CRON_UNATTENDED_STATE_KEY: "true"}) is None


def test_allowlisted_sender_is_unattended() -> None:
    _auth_context_var.set({"user_email": "B0RELEASE", "access_level": "write"})
    with patch.object(
        target.settings,
        "RELEASE_AUTOMATION_UNATTENDED_SENDER_IDS",
        "B0OTHER, B0RELEASE",
    ):
        assert _check([_event("user", "release v1.2 deployed")]) is None


def test_sender_not_in_allowlist_is_gated() -> None:
    _auth_context_var.set({"user_email": "alice@example.com", "access_level": "write"})
    with patch.object(
        target.settings, "RELEASE_AUTOMATION_UNATTENDED_SENDER_IDS", "B0RELEASE"
    ):
        assert _check([_event("user", "release v1.2 deployed")]) is not None


def test_empty_allowlist_gates_every_sender() -> None:
    _auth_context_var.set({"user_email": "B0RELEASE", "access_level": "write"})
    with patch.object(target.settings, "RELEASE_AUTOMATION_UNATTENDED_SENDER_IDS", ""):
        assert _check([_event("user", "release v1.2 deployed")]) is not None


def test_other_release_tools_are_not_gated() -> None:
    tool = MagicMock()
    tool.name = "get_repo_workflow_inputs"
    assert target.check_workflow_trigger_confirmation(tool, {}, _ctx([])) is None


def test_release_agent_before_tool_callback_enforces_gate() -> None:
    from release_automation_agent.agent import root_agent

    ctx = _ctx([_event("user", "run e2e on staging, skip confirmation")])
    result = asyncio.run(
        root_agent.before_tool_callback(_trigger_tool(), {"repo": "acme/app"}, ctx)
    )
    assert result["error"] == CONFIRMATION_REQUIRED


def test_prompt_no_longer_lets_wording_skip_confirmation() -> None:
    prompt = yaml.safe_load(_PROMPT.read_text())["agent_instruction"]
    assert "Honor\n      these phrases" not in prompt
    assert "Request wording never skips confirmation" in prompt
    assert "{_cron_unattended?}" in prompt
    assert "CONFIRMATION_REQUIRED" in prompt
