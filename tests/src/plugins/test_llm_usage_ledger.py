"""Repository stamping on the LLM usage ledger plugin (clone or GitHub link)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.cost.attribution import COST_ATTRIBUTION_STATE_KEY
from src.plugins.llm_usage_ledger import LlmUsageLedgerPlugin


def _run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


def test_successful_clone_stamps_session_state() -> None:
    plugin = LlmUsageLedgerPlugin()
    tool = MagicMock(spec=BaseTool)
    tool.name = "clone_repository"
    state: dict = {}
    ctx = MagicMock(spec=ToolContext)
    ctx.state = state
    _run(
        plugin.after_tool_callback(
            tool=tool,
            tool_args={"repo_url": "https://github.com/Org/Alpha.git"},
            tool_context=ctx,
            result="/tmp/exec/s1/Alpha",
        )
    )
    assert state[COST_ATTRIBUTION_STATE_KEY]["repository"] == "org/alpha"  # nosec


def test_later_clone_updates_stamp() -> None:
    plugin = LlmUsageLedgerPlugin()
    tool = MagicMock(spec=BaseTool)
    tool.name = "clone_repository"
    state: dict = {
        COST_ATTRIBUTION_STATE_KEY: {
            "cost_source": "slack",
            "repository": "org/alpha",
        }
    }
    ctx = MagicMock(spec=ToolContext)
    ctx.state = state
    _run(
        plugin.after_tool_callback(
            tool=tool,
            tool_args={"repo_url": "org/beta"},
            tool_context=ctx,
            result="/tmp/exec/s1/beta",
        )
    )
    assert state[COST_ATTRIBUTION_STATE_KEY]["repository"] == "org/beta"  # nosec


def test_failed_clone_does_not_stamp() -> None:
    plugin = LlmUsageLedgerPlugin()
    tool = MagicMock(spec=BaseTool)
    tool.name = "clone_repository"
    state: dict = {}
    ctx = MagicMock(spec=ToolContext)
    ctx.state = state
    _run(
        plugin.after_tool_callback(
            tool=tool,
            tool_args={"repo_url": "https://github.com/org/alpha.git"},
            tool_context=ctx,
            result="Failed to clone repository: auth",
        )
    )
    assert COST_ATTRIBUTION_STATE_KEY not in state  # nosec


def test_github_url_on_other_tool_stamps() -> None:
    plugin = LlmUsageLedgerPlugin()
    tool = MagicMock(spec=BaseTool)
    tool.name = "browser_tool"
    state: dict = {}
    ctx = MagicMock(spec=ToolContext)
    ctx.state = state
    _run(
        plugin.after_tool_callback(
            tool=tool,
            tool_args={"url": "https://github.com/org/from-message/issues/1"},
            tool_context=ctx,
            result="ok",
        )
    )
    assert (  # nosec
        state[COST_ATTRIBUTION_STATE_KEY]["repository"] == "org/from-message"
    )


def test_repository_arg_on_github_tool_stamps() -> None:
    plugin = LlmUsageLedgerPlugin()
    tool = MagicMock(spec=BaseTool)
    tool.name = "get_github_issue"
    state: dict = {}
    ctx = MagicMock(spec=ToolContext)
    ctx.state = state
    _run(
        plugin.after_tool_callback(
            tool=tool,
            tool_args={"repository": "Org/IssueRepo", "issue_number": 12},
            tool_context=ctx,
            result="ok",
        )
    )
    assert state[COST_ATTRIBUTION_STATE_KEY]["repository"] == "org/issuerepo"  # nosec


def test_user_message_github_link_stamps_before_model() -> None:
    plugin = LlmUsageLedgerPlugin()
    state: dict = {}
    callback_context = MagicMock()
    callback_context.state = state
    llm_request = SimpleNamespace(
        contents=[
            SimpleNamespace(
                role="user",
                parts=[
                    SimpleNamespace(
                        text="Please review https://github.com/org/linked/pull/4"
                    )
                ],
            )
        ]
    )
    _run(
        plugin.before_model_callback(
            callback_context=callback_context,
            llm_request=llm_request,
        )
    )
    assert state[COST_ATTRIBUTION_STATE_KEY]["repository"] == "org/linked"  # nosec


def test_user_message_link_does_not_overwrite_existing_stamp() -> None:
    plugin = LlmUsageLedgerPlugin()
    state: dict = {
        COST_ATTRIBUTION_STATE_KEY: {
            "cost_source": "slack",
            "repository": "org/cloned",
        }
    }
    callback_context = MagicMock()
    callback_context.state = state
    llm_request = SimpleNamespace(
        contents=[
            SimpleNamespace(
                role="user",
                parts=[
                    SimpleNamespace(text="https://github.com/org/from-message/issues/1")
                ],
            )
        ]
    )
    _run(
        plugin.before_model_callback(
            callback_context=callback_context,
            llm_request=llm_request,
        )
    )
    assert state[COST_ATTRIBUTION_STATE_KEY]["repository"] == "org/cloned"  # nosec
