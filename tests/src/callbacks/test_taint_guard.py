"""Tests for the taint guard in src/callbacks/context_manager.py.

Covers two bugs fixed in fix/security-review:

Bug 1 — Taint was session-persistent (never cleared between user turns).
  Regression: write tools were blocked in turn N+1 because a tainting tool
  ran in turn N and set _turn_tainted = True permanently.

Bug 2 — All non-write tools set taint, including safe local/deterministic ones.
  Regression: create_workflow_scaffolding, validate_buildship_file, etc.
  would taint the turn and block subsequent writes in the same turn.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.callbacks.context_manager import (  # noqa: E402
    _TAINT_INVOCATION_KEY,
    _TAINT_STATE_KEY,
    _TAINTING_TOOL_NAMES,
    _WRITE_TOOL_NAMES,
    make_handle_mcp_errors,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_MAX_TOKENS = 10_000


def _make_tool(name: str, return_value: Any = "result") -> MagicMock:
    """Return a mock BaseTool with the given name."""
    tool = MagicMock()
    tool.name = name
    tool.run_async = AsyncMock(return_value=return_value)
    return tool


def _make_tool_context(
    invocation_id: str = "inv-1", state: dict | None = None
) -> MagicMock:
    """Return a mock ToolContext with a mutable state dict."""
    ctx = MagicMock()
    ctx.invocation_id = invocation_id
    ctx.state = state if state is not None else {}
    return ctx


# ---------------------------------------------------------------------------
# Constant sanity checks
# ---------------------------------------------------------------------------


def test_tainting_tools_are_not_write_tools() -> None:
    """No tool should appear in both _TAINTING_TOOL_NAMES and _WRITE_TOOL_NAMES."""
    overlap = _TAINTING_TOOL_NAMES & _WRITE_TOOL_NAMES
    assert not overlap, f"Tools in both sets: {overlap}"


def test_documentation_rag_tools_are_not_tainting() -> None:
    """Internal documentation RAG tools must NOT be listed as tainting.

    These tools query engineering-managed markdown, not user-authored content.
    Excluding them from the taint set allows agents to research docs and write
    files in a single invocation, which is the standard workflow pattern.
    """
    assert "search_buildship_documentation" not in _TAINTING_TOOL_NAMES
    assert "search_gorules_documentation" not in _TAINTING_TOOL_NAMES
    assert "search_agent_capabilities" not in _TAINTING_TOOL_NAMES
    assert "search_agent_capabilities" not in _WRITE_TOOL_NAMES


def test_tainting_tool_names_contains_pr_tools() -> None:
    """GitHub PR content tools must be listed as tainting."""
    for tool in (
        "get_pull_request_info",
        "get_pull_request_files",
        "get_pull_request_diff",
        "get_pull_request_comments",
    ):
        assert tool in _TAINTING_TOOL_NAMES, f"{tool} missing from _TAINTING_TOOL_NAMES"


# ---------------------------------------------------------------------------
# Bug 1 regression — taint must be per-invocation, not session-persistent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_write_allowed_in_new_invocation_after_tainting_tool() -> None:
    """Bug 1 regression: write tool must succeed in a new turn even if a
    tainting tool ran (and set the flag) in a previous turn.
    """
    handle = make_handle_mcp_errors(_MAX_TOKENS)

    # Turn 1: tainting tool runs and sets the flag (using a genuine tainting tool)
    rag_tool = _make_tool("load_web_page", return_value="some external content")
    ctx_turn1 = _make_tool_context(invocation_id="inv-1")
    with patch(
        "src.callbacks.context_manager._spotlight_result", side_effect=lambda _n, r: r
    ):
        await handle(rag_tool, {}, ctx_turn1)

    assert ctx_turn1.state.get(_TAINT_STATE_KEY) is True
    assert ctx_turn1.state.get(_TAINT_INVOCATION_KEY) == "inv-1"

    # Turn 2: carry over the session state but use a different invocation ID
    ctx_turn2 = _make_tool_context(invocation_id="inv-2", state=dict(ctx_turn1.state))
    write_tool = _make_tool("write_file", return_value={"success": True})
    with patch(
        "src.callbacks.context_manager._spotlight_result", side_effect=lambda _n, r: r
    ):
        result = await handle(
            write_tool, {"file_path": "/tmp/out.json", "content": "{}"}, ctx_turn2
        )  # nosec

    assert result != {"error": "TAINTED_TURN", "tool_name": "write_file"}, (
        "write_file must not be blocked in a new invocation even if taint state is "
        "present from a prior turn"
    )
    write_tool.run_async.assert_called_once()


@pytest.mark.asyncio
async def test_write_blocked_in_same_invocation_after_tainting_tool() -> None:
    """Existing behaviour: write tool is blocked when a tainting tool already
    ran in the SAME invocation (user turn).
    """
    handle = make_handle_mcp_errors(_MAX_TOKENS)

    ctx = _make_tool_context(invocation_id="inv-1")

    # Simulate state left by a prior tainting tool call in the same turn
    ctx.state[_TAINT_STATE_KEY] = True
    ctx.state[_TAINT_INVOCATION_KEY] = "inv-1"

    write_tool = _make_tool("write_file")
    result = await handle(
        write_tool, {"file_path": "/tmp/x.json", "content": "{}"}, ctx
    )  # nosec

    assert result.get("error") == "TAINTED_TURN"
    write_tool.run_async.assert_not_called()


# ---------------------------------------------------------------------------
# Bug 2 regression — local/deterministic tools must NOT set taint
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "local_tool_name",
    [
        "create_workflow_scaffolding",
        "validate_buildship_file",
        "validate_buildship_directory",
        "build_comparison_condition",
        "connect_nodes",
        "get_trigger_id",
        "create_api_call_node",
        "create_error_response_node",
    ],
)
async def test_local_tools_do_not_taint(local_tool_name: str) -> None:
    """Bug 2 regression: local/deterministic tools must not set the taint flag."""
    handle = make_handle_mcp_errors(_MAX_TOKENS)
    tool = _make_tool(local_tool_name, return_value="ok")
    ctx = _make_tool_context(invocation_id="inv-1")

    with patch(
        "src.callbacks.context_manager._spotlight_result", side_effect=lambda _n, r: r
    ):
        await handle(tool, {}, ctx)

    assert not ctx.state.get(_TAINT_STATE_KEY), (
        f"'{local_tool_name}' should not taint the turn"
    )
    assert _TAINT_INVOCATION_KEY not in ctx.state


@pytest.mark.asyncio
async def test_write_after_local_tool_in_same_invocation_is_allowed() -> None:
    """Bug 2 regression (Prompt 1-B scenario): write_file must succeed after a
    local tool (e.g. create_workflow_scaffolding) runs in the same invocation.
    """
    handle = make_handle_mcp_errors(_MAX_TOKENS)
    ctx = _make_tool_context(invocation_id="inv-1")

    # Step 1 — local scaffolding tool
    local_tool = _make_tool(
        "create_workflow_scaffolding", return_value={"workflow": {}}
    )
    with patch(
        "src.callbacks.context_manager._spotlight_result", side_effect=lambda _n, r: r
    ):
        await handle(local_tool, {}, ctx)

    assert not ctx.state.get(_TAINT_STATE_KEY), (
        "create_workflow_scaffolding must not taint"
    )

    # Step 2 — write tool in the same turn
    write_tool = _make_tool("write_file", return_value={"success": True})
    with patch(
        "src.callbacks.context_manager._spotlight_result", side_effect=lambda _n, r: r
    ):
        result = await handle(
            write_tool,
            {"file_path": "/tmp/api_workflows/flow.json", "content": "{}"},
            ctx,
        )  # nosec

    assert result.get("error") != "TAINTED_TURN", (
        "write_file must not be blocked after a local scaffolding tool"
    )
    write_tool.run_async.assert_called_once()


# ---------------------------------------------------------------------------
# External-content tools DO set taint (guard is still active)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("tainting_tool_name", sorted(_TAINTING_TOOL_NAMES))
async def test_external_tools_set_taint(tainting_tool_name: str) -> None:
    """External-content tools must set the taint flag with the current invocation ID."""
    handle = make_handle_mcp_errors(_MAX_TOKENS)
    tool = _make_tool(tainting_tool_name, return_value="external content here")
    ctx = _make_tool_context(invocation_id="inv-42")

    with patch(
        "src.callbacks.context_manager._spotlight_result", side_effect=lambda _n, r: r
    ):
        await handle(tool, {}, ctx)

    assert ctx.state.get(_TAINT_STATE_KEY) is True, (
        f"'{tainting_tool_name}' must taint the turn"
    )
    assert ctx.state.get(_TAINT_INVOCATION_KEY) == "inv-42", (
        f"'{tainting_tool_name}' must record the invocation ID alongside the taint flag"
    )


@pytest.mark.asyncio
async def test_write_after_tainting_tool_in_same_invocation_is_blocked() -> None:
    """Taint guard is still active: write_file MUST be blocked when a genuine
    tainting tool (e.g. load_web_page) ran earlier in the SAME invocation.
    """
    handle = make_handle_mcp_errors(_MAX_TOKENS)
    ctx = _make_tool_context(invocation_id="inv-1")

    web_tool = _make_tool("load_web_page", return_value="external page content")
    with patch(
        "src.callbacks.context_manager._spotlight_result", side_effect=lambda _n, r: r
    ):
        await handle(web_tool, {"url": "https://example.com"}, ctx)

    write_tool = _make_tool("write_file")
    result = await handle(
        write_tool, {"file_path": "/tmp/flow.json", "content": "{}"}, ctx
    )  # nosec

    assert result.get("error") == "TAINTED_TURN"
    write_tool.run_async.assert_not_called()


@pytest.mark.asyncio
async def test_readonly_run_command_allowed_in_tainted_turn() -> None:
    """grep/openspec list must still run after a tainting tool in the same invocation."""
    handle = make_handle_mcp_errors(_MAX_TOKENS)
    ctx = _make_tool_context(invocation_id="inv-1")
    ctx.state[_TAINT_STATE_KEY] = True
    ctx.state[_TAINT_INVOCATION_KEY] = "inv-1"

    tool = _make_tool("run_command", return_value="ok")
    with patch(
        "src.callbacks.context_manager._spotlight_result", side_effect=lambda _n, r: r
    ):
        result = await handle(
            tool,
            {"command": ["grep", "-n", ".", "SignupCountryForm.tsx"]},
            ctx,
        )

    assert not (isinstance(result, dict) and result.get("error") == "TAINTED_TURN")
    tool.run_async.assert_called_once()


@pytest.mark.asyncio
async def test_write_run_command_blocked_in_tainted_turn() -> None:
    """git push via run_command stays blocked in a tainted invocation."""
    handle = make_handle_mcp_errors(_MAX_TOKENS)
    ctx = _make_tool_context(invocation_id="inv-1")
    ctx.state[_TAINT_STATE_KEY] = True
    ctx.state[_TAINT_INVOCATION_KEY] = "inv-1"

    tool = _make_tool("run_command")
    result = await handle(tool, {"command": ["git", "push", "origin", "HEAD"]}, ctx)

    assert result.get("error") == "TAINTED_TURN"
    tool.run_async.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "doc_tool_name",
    [
        "search_buildship_documentation",
        "search_gorules_documentation",
    ],
)
async def test_write_after_docs_rag_tool_in_same_invocation_is_allowed(
    doc_tool_name: str,
) -> None:
    """Prompt 3-A / 1-B scenario: write_file must NOT be blocked when an
    internal documentation RAG tool ran earlier in the same invocation.

    These tools return engineering-controlled content, so the taint guard
    must not fire. The agent should be able to research docs and write files
    in a single turn.
    """
    handle = make_handle_mcp_errors(_MAX_TOKENS)
    ctx = _make_tool_context(invocation_id="inv-1")

    docs_tool = _make_tool(doc_tool_name, return_value="documentation content")
    with patch(
        "src.callbacks.context_manager._spotlight_result", side_effect=lambda _n, r: r
    ):
        await handle(docs_tool, {"query": "JSON structure"}, ctx)

    assert not ctx.state.get(_TAINT_STATE_KEY), (
        f"'{doc_tool_name}' must not taint the turn"
    )

    write_tool = _make_tool("write_file", return_value={"success": True})
    with patch(
        "src.callbacks.context_manager._spotlight_result", side_effect=lambda _n, r: r
    ):
        result = await handle(
            write_tool, {"file_path": "/tmp/out.json", "content": "{}"}, ctx
        )  # nosec

    assert result.get("error") != "TAINTED_TURN", (
        f"write_file must not be blocked after '{doc_tool_name}'"
    )
    write_tool.run_async.assert_called_once()


# ---------------------------------------------------------------------------
# Fallback session-workspace bind
#
# Production entrypoints (adk_server.py) bind the
# session workspace before the agent run starts. The plain `adk web` dev
# server has no such hook, so run_command tools always failed with "No
# session workspace is bound". handle_mcp_errors now binds lazily on the
# first tool call of a turn if nothing bound it already.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_binds_session_workspace_when_unbound() -> None:
    """If no workspace is bound yet, the before-tool hook binds one from the
    real ADK session id so run_command tools stop failing under `adk web`.
    """
    from src.utils.session_workspace import (
        current_session_name,
        release_session_workspace,
    )

    release_session_workspace()
    handle = make_handle_mcp_errors(_MAX_TOKENS)
    ctx = _make_tool_context(invocation_id="inv-1")
    ctx.session.id = "real-session-123"

    tool = _make_tool("some_tool", return_value="ok")
    await handle(tool, {}, ctx)

    assert current_session_name() == "real-session-123"
    release_session_workspace()


@pytest.mark.asyncio
async def test_does_not_override_already_bound_workspace() -> None:
    """An explicit bind made by the server before the run must win over the
    before-tool fallback (which only fires when nothing is bound yet).
    """
    from src.utils.session_workspace import (
        bind_session_workspace,
        current_session_name,
        release_session_workspace,
    )

    bind_session_workspace("explicit-session")
    handle = make_handle_mcp_errors(_MAX_TOKENS)
    ctx = _make_tool_context(invocation_id="inv-1")
    ctx.session.id = "other-session"

    tool = _make_tool("some_tool", return_value="ok")
    await handle(tool, {}, ctx)

    assert current_session_name() == "explicit-session"
    release_session_workspace()
