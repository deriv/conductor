"""Quality-checks worker is measurement-only."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from discovery_agent.sub_agents.quality_checks_worker.tools import (
    get_quality_checks_worker_tools,
)


def _tool_names() -> set[str]:
    return {
        getattr(tool, "name", None) or getattr(tool, "__name__", "")
        for tool in get_quality_checks_worker_tools()
    }


def test_worker_cannot_file_clone_or_slack() -> None:
    names = _tool_names()
    assert "create_github_issue" not in names
    assert "clone_repository" not in names
    assert "create_pull_request" not in names
    assert "push_files" not in names
    assert "slack_send_message" not in names
    assert "post_file_to_slack" not in names


def test_worker_instruction_requires_skip_reason() -> None:
    from discovery_agent.sub_agents.quality_checks_worker.agent import (
        WORKER_INSTRUCTION,
    )

    assert "skip_reason" in WORKER_INSTRUCTION
    assert "Silent omit" in WORKER_INSTRUCTION
    assert "names" in WORKER_INSTRUCTION
    assert "not URLs" in WORKER_INSTRUCTION
    assert "keep exploring" in WORKER_INSTRUCTION
    assert "the parent did not" in WORKER_INSTRUCTION
    assert "map the site" in WORKER_INSTRUCTION


def test_worker_can_browse_and_read_rulebooks() -> None:
    names = _tool_names()
    assert "browser_tool" in names
    assert "read_text_file" in names
    assert "performance_tool" in names
    assert "write_file" in names


def test_worker_writes_only_under_qvalidator() -> None:
    from discovery_agent.sub_agents.quality_checks_worker.tools import _under_qvalidator

    workspace = "/workspace/exec/sess"
    with patch(
        "discovery_agent.sub_agents.quality_checks_worker.tools.current_session_workspace",
        return_value=workspace,
    ):
        assert _under_qvalidator(f"{workspace}/qvalidator/smoke1/usab-a11y/obs.md")
        assert not _under_qvalidator(
            f"{workspace}/github_tools_abc/quality-automation/skills/quality-checks/SKILL.md"
        )


def test_write_wrappers_are_async() -> None:
    """Regression: sync wrappers returning bare coroutines poisoned ADK tracing.

    A sync def returning _write_file(...) (a coroutine object) becomes the ADK
    tool result verbatim; the next trace_call_llm then crashes with
    PydanticSerializationError: Unable to serialize unknown type: <class 'coroutine'>.
    """
    from discovery_agent.sub_agents.quality_checks_worker import tools

    assert asyncio.iscoroutinefunction(tools.write_file)
    assert asyncio.iscoroutinefunction(tools.create_directory)


@pytest.mark.asyncio
async def test_write_file_awaits_underlying_call() -> None:
    from discovery_agent.sub_agents.quality_checks_worker import tools

    workspace = "/workspace/exec/sess"
    path = f"{workspace}/qvalidator/smoke1/usab-a11y/obs.md"
    with (
        patch.object(tools, "current_session_workspace", return_value=workspace),
        patch.object(
            tools, "_write_file", new=AsyncMock(return_value={"success": True})
        ) as mock_write,
    ):
        result = await tools.write_file(path, "obs")
    assert result == {"success": True}
    mock_write.assert_awaited_once_with(path, "obs", encoding="utf-8")


@pytest.mark.asyncio
async def test_create_directory_awaits_underlying_call() -> None:
    from discovery_agent.sub_agents.quality_checks_worker import tools

    workspace = "/workspace/exec/sess"
    path = f"{workspace}/qvalidator/smoke1/usab-a11y"
    with (
        patch.object(tools, "current_session_workspace", return_value=workspace),
        patch.object(
            tools, "_create_directory", new=AsyncMock(return_value={"success": True})
        ) as mock_mkdir,
    ):
        result = await tools.create_directory(path)
    assert result == {"success": True}
    mock_mkdir.assert_awaited_once_with(path)


@pytest.mark.asyncio
async def test_denied_paths_return_dict_without_calling_underlying() -> None:
    from discovery_agent.sub_agents.quality_checks_worker import tools

    with (
        patch.object(
            tools, "current_session_workspace", return_value="/workspace/exec/sess"
        ),
        patch.object(tools, "_write_file", new=AsyncMock()) as mock_write,
        patch.object(tools, "_create_directory", new=AsyncMock()) as mock_mkdir,
    ):
        write_result = await tools.write_file("/etc/passwd", "x")
        mkdir_result = await tools.create_directory("/etc/evil")
    assert write_result["success"] is False
    assert mkdir_result["success"] is False
    mock_write.assert_not_awaited()
    mock_mkdir.assert_not_awaited()
