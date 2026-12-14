"""Tests for issue-to-PR Slack plan posting and approval gate."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from google.adk.agents.callback_context import CallbackContext
from google.adk.tools.tool_context import ToolContext

from issue_to_pr_agent.callbacks.plan_approval import (
    PLAN_APPROVED_KEY,
    PLAN_POSTED_KEY,
    PLANNING_TOOLS,
    check_plan_approval_gate,
    detect_plan_approval_from_user_message,
    is_approval_message,
    make_chained_before_tool_callback,
)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("yes", True),
        ("Approved", True),
        ("Go ahead please", True),
        ("implement it", True),
        ("<@U123> yes", True),
        ("The user confirmed yes — proceed with the implementation.", True),
        ("User approved. Implement issue #15.", True),
        ("maybe later", False),
        ("Can you change the plan?", False),
    ],
)
def test_is_approval_message(message: str, expected: bool) -> None:
    assert is_approval_message(message) is expected


def test_planning_tools_whitelist_is_empty() -> None:
    """No tool name bypasses the gate outright; OpenSpec artifacts are path-gated instead."""
    assert PLANNING_TOOLS == frozenset()


def test_detect_plan_approval_sets_state(monkeypatch) -> None:
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    callback_context = MagicMock(spec=CallbackContext)
    callback_context.state = {PLAN_POSTED_KEY: True, PLAN_APPROVED_KEY: False}
    part = MagicMock()
    part.text = "Yes, go ahead"
    callback_context.user_content = MagicMock(parts=[part])
    callback_context.session = MagicMock(events=[])

    detect_plan_approval_from_user_message(callback_context)

    assert callback_context.state[PLAN_APPROVED_KEY] is True


def test_detect_plan_approval_sets_posted_when_plan_only_in_chat(monkeypatch) -> None:
    """Chat-presented plans open the gate on explicit approval alone."""
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    callback_context = MagicMock(spec=CallbackContext)
    callback_context.state = {}
    part = MagicMock()
    part.text = "Approved"
    callback_context.user_content = MagicMock(parts=[part])
    callback_context.session = MagicMock(events=[])

    detect_plan_approval_from_user_message(callback_context)

    assert callback_context.state[PLAN_POSTED_KEY] is True
    assert callback_context.state[PLAN_APPROVED_KEY] is True


def test_detect_plan_approval_from_session_user_event(monkeypatch) -> None:
    """Raw Slack confirmation in session history when user_content is a relay."""
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    callback_context = MagicMock(spec=CallbackContext)
    callback_context.state = {}

    relay_part = MagicMock()
    relay_part.text = (
        "Implement the one-line fix in internal/api/response.go for issue #15."
    )
    callback_context.user_content = MagicMock(parts=[relay_part])

    user_part = MagicMock()
    user_part.text = "yes"
    user_event = MagicMock(author="user", content=MagicMock(parts=[user_part]))
    callback_context.session = MagicMock(events=[user_event])

    detect_plan_approval_from_user_message(callback_context)

    assert callback_context.state[PLAN_APPROVED_KEY] is True


def test_detect_plan_approval_skipped_in_ci_mode(monkeypatch) -> None:
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    callback_context = MagicMock(spec=CallbackContext)
    callback_context.state = {PLAN_POSTED_KEY: True, PLAN_APPROVED_KEY: False}
    part = MagicMock()
    part.text = "yes"
    callback_context.user_content = MagicMock(parts=[part])
    callback_context.session = MagicMock(events=[])

    detect_plan_approval_from_user_message(callback_context)

    assert callback_context.state[PLAN_APPROVED_KEY] is False


def _empty_tool_context(state: dict | None = None) -> MagicMock:
    tool_context = MagicMock(spec=ToolContext)
    tool_context.state = state if state is not None else {}
    tool_context.user_content = MagicMock(parts=[])
    tool_context.session = MagicMock(events=[])
    return tool_context


def test_check_plan_approval_gate_ci_mode_allows_writes(monkeypatch) -> None:
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    tool = Mock()
    tool.name = "create_branch"
    tool_context = _empty_tool_context()

    assert check_plan_approval_gate(tool, {}, tool_context) is None


def test_check_plan_approval_gate_blocks_before_plan(monkeypatch) -> None:
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    tool = Mock()
    tool.name = "create_branch"
    tool_context = _empty_tool_context()

    result = check_plan_approval_gate(tool, {}, tool_context)

    assert result is not None
    assert result["error"] == "PLAN_REQUIRED"
    assert "openspec_create_change" in result["message"]


def test_check_plan_approval_gate_allows_openspec_change_writes_before_approval(
    monkeypatch,
) -> None:
    """Drafting proposal/tasks under openspec/changes/ is allowed pre-approval."""
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    tool = Mock()
    tool.name = "write_file"
    tool_context = _empty_tool_context()

    result = check_plan_approval_gate(
        tool,
        {"file_path": "/tmp/repo/openspec/changes/fix-123/proposal.md"},
        tool_context,
    )

    assert result is None


def test_check_plan_approval_gate_blocks_traversal_disguised_as_openspec_path(
    monkeypatch,
) -> None:
    """A ``../`` payload containing the openspec/changes/ substring but
    resolving outside it must still require approval — not be waved through
    as a pre-approval planning write."""
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    tool = Mock()
    tool.name = "write_file"
    tool_context = _empty_tool_context()

    result = check_plan_approval_gate(
        tool,
        {"file_path": "/tmp/repo/openspec/changes/fix-123/../../../src/app.py"},
        tool_context,
    )

    assert result is not None
    assert result["error"] == "PLAN_REQUIRED"


def test_check_plan_approval_gate_blocks_code_writes_before_approval(
    monkeypatch,
) -> None:
    """Writing outside openspec/changes/ still requires approval."""
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    tool = Mock()
    tool.name = "write_file"
    tool_context = _empty_tool_context()

    result = check_plan_approval_gate(
        tool,
        {"file_path": "/tmp/repo/src/app.py"},
        tool_context,
    )

    assert result is not None
    assert result["error"] == "PLAN_REQUIRED"


def test_check_plan_approval_gate_blocks_shared_spec_tree_writes_before_approval(
    monkeypatch,
) -> None:
    """openspec/specs/ is the shared, already-accepted spec tree — not the
    plan being drafted — so writes there still require approval."""
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    tool = Mock()
    tool.name = "write_file"
    tool_context = _empty_tool_context()

    result = check_plan_approval_gate(
        tool,
        {"file_path": "/tmp/repo/openspec/specs/some-capability/spec.md"},
        tool_context,
    )

    assert result is not None
    assert result["error"] == "PLAN_REQUIRED"


def test_check_plan_approval_gate_allows_openspec_archive_move_before_approval(
    monkeypatch,
) -> None:
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    tool = Mock()
    tool.name = "move_file"
    tool_context = _empty_tool_context()

    result = check_plan_approval_gate(
        tool,
        {
            "source_path": "/tmp/repo/openspec/changes/fix-123",
            "destination_path": "/tmp/repo/openspec/changes/archive/2026-08-04-fix-123",
        },
        tool_context,
    )

    assert result is None


def test_check_plan_approval_gate_blocks_after_plan_before_approval(
    monkeypatch,
) -> None:
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    tool = Mock()
    tool.name = "edit_file"
    tool_context = _empty_tool_context(
        {PLAN_POSTED_KEY: True, PLAN_APPROVED_KEY: False},
    )

    result = check_plan_approval_gate(
        tool, {"file_path": "/tmp/repo/src/app.py"}, tool_context
    )

    assert result is not None
    assert result["error"] == "PLAN_NOT_APPROVED"


def test_check_plan_approval_gate_allows_after_approval(monkeypatch) -> None:
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    tool = Mock()
    tool.name = "create_pull_request"
    tool_context = _empty_tool_context(
        {PLAN_POSTED_KEY: True, PLAN_APPROVED_KEY: True},
    )

    assert check_plan_approval_gate(tool, {}, tool_context) is None


def test_check_plan_approval_gate_allows_chat_only_approval(monkeypatch) -> None:
    """Both keys set by detect_plan_approval when plan was only shown in chat."""
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    tool = Mock()
    tool.name = "run_command"
    tool_context = _empty_tool_context(
        {PLAN_POSTED_KEY: True, PLAN_APPROVED_KEY: True},
    )

    assert check_plan_approval_gate(tool, {}, tool_context) is None


def test_check_plan_approval_gate_allows_clone_before_plan(monkeypatch) -> None:
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    tool = Mock()
    tool.name = "clone_repository"
    tool_context = _empty_tool_context()

    assert check_plan_approval_gate(tool, {}, tool_context) is None


@pytest.mark.asyncio
async def test_chained_before_tool_blocks_without_calling_base(monkeypatch) -> None:
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    base = AsyncMock(return_value={"ok": True})
    chained = make_chained_before_tool_callback(base)

    tool = Mock()
    tool.name = "write_file"
    tool_context = _empty_tool_context()

    result = await chained(tool, {"file_path": "/tmp/repo/src/app.py"}, tool_context)

    assert result["error"] == "PLAN_REQUIRED"
    base.assert_not_awaited()


@pytest.mark.asyncio
async def test_chained_before_tool_opens_gate_on_relayed_approval(monkeypatch) -> None:
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    base = AsyncMock(return_value={"ok": True})
    chained = make_chained_before_tool_callback(base)

    tool = Mock()
    tool.name = "run_command"
    tool_context = MagicMock(spec=ToolContext)
    tool_context.state = {}

    relay_part = MagicMock()
    relay_part.text = "User approved — proceed with the fix."
    tool_context.user_content = MagicMock(parts=[relay_part])
    tool_context.session = MagicMock(events=[])

    result = await chained(tool, {}, tool_context)

    assert result == {"ok": True}
    base.assert_awaited_once()


@pytest.mark.asyncio
async def test_chained_before_tool_delegates_when_already_approved(monkeypatch) -> None:
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    base = AsyncMock(return_value={"ok": True})
    chained = make_chained_before_tool_callback(base)

    tool = Mock()
    tool.name = "write_file"
    tool_context = _empty_tool_context(
        {PLAN_POSTED_KEY: True, PLAN_APPROVED_KEY: True},
    )

    result = await chained(tool, {"path": "x"}, tool_context)

    assert result == {"ok": True}
    base.assert_awaited_once()
