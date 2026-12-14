"""Regression: sync ADK tools must not block the asyncio event loop."""

from __future__ import annotations

import asyncio
import inspect
import time

import pytest
from google.adk.tools.function_tool import FunctionTool
from google.adk.tools.tool_context import ToolContext

from src.tools.async_offload import install_function_tool_offload, offload_sync_tool


@pytest.mark.asyncio
async def test_offload_sync_tool_does_not_block_event_loop() -> None:
    """A slow sync tool must leave the loop free for other coroutines."""
    sleep_completed = False

    async def _quick() -> None:
        nonlocal sleep_completed
        await asyncio.sleep(0.05)
        sleep_completed = True

    def _slow(value: str) -> str:
        time.sleep(0.2)
        return value

    tool = offload_sync_tool(_slow)
    assert inspect.iscoroutinefunction(tool)  # nosec B101

    quick_task = asyncio.create_task(_quick())
    result = await tool("ok")
    await quick_task

    assert result == "ok"  # nosec B101
    assert sleep_completed, "event loop was blocked by sync tool I/O"  # nosec B101


@pytest.mark.asyncio
async def test_offload_sync_tool_leaves_async_unchanged() -> None:
    async def _already_async() -> str:
        return "async"

    wrapped = offload_sync_tool(_already_async)
    assert wrapped is _already_async  # nosec B101
    assert await wrapped() == "async"  # nosec B101


def test_offload_sync_tool_preserves_tool_context_for_adk_declaration() -> None:
    """Postponed ToolContext annotations must not NameError in FunctionTool."""

    def _sync_tool(path: str, tool_context: ToolContext) -> dict:
        """Read a path (tool_context injected by ADK)."""
        _ = tool_context
        return {"path": path}

    wrapped = offload_sync_tool(_sync_tool)
    declaration = FunctionTool(wrapped)._get_declaration()
    assert declaration is not None  # nosec B101
    assert declaration.name == "_sync_tool"  # nosec B101
    # ADK 2.8: parameters_json_schema; older ADK: Gemini proto parameters.
    if declaration.parameters_json_schema:
        props = declaration.parameters_json_schema.get("properties") or {}
    else:
        props = declaration.parameters.properties if declaration.parameters else {}
    assert "path" in props  # nosec B101
    assert "tool_context" not in props  # nosec B101


def test_inject_memory_tools_offloads_sync_callables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Orchestrators that only call inject_memory_tools still leave the loop free."""
    monkeypatch.setattr("src.agents.long_term_memory.memory_enabled", lambda: False)

    def _sync_tool() -> str:
        return "ok"

    from src.agents.long_term_memory import inject_memory_tools

    tools = inject_memory_tools([_sync_tool])
    assert inspect.iscoroutinefunction(tools[0])  # nosec B101


@pytest.mark.asyncio
async def test_function_tool_sync_func_does_not_block_event_loop() -> None:
    """FunctionTool(sync) must offload even when never passed through wrap."""
    install_function_tool_offload()

    sleep_completed = False

    async def _quick() -> None:
        nonlocal sleep_completed
        await asyncio.sleep(0.05)
        sleep_completed = True

    def _slow() -> str:
        time.sleep(0.2)
        return "ok"

    tool = FunctionTool(_slow)
    quick_task = asyncio.create_task(_quick())
    result = await tool._invoke_callable(tool.func, {})
    await quick_task

    assert result == "ok"  # nosec B101
    assert sleep_completed, "event loop was blocked by FunctionTool sync func"  # nosec B101


@pytest.mark.asyncio
async def test_function_tool_async_func_stays_on_loop() -> None:
    async def _already_async() -> str:
        await asyncio.sleep(0)
        return "async"

    tool = FunctionTool(_already_async)
    assert await tool._invoke_callable(tool.func, {}) == "async"  # nosec B101


def test_offload_sync_tool_rebuilds_function_tool_around_async_func() -> None:
    def _slow() -> str:
        return "ok"

    wrapped = offload_sync_tool(FunctionTool(_slow))
    assert isinstance(wrapped, FunctionTool)  # nosec B101
    assert inspect.iscoroutinefunction(wrapped.func)  # nosec B101


def test_hot_path_tools_are_sync_and_offloaded_to_worker_threads() -> None:
    """FS/shell/OpenSpec tools are sync; ADK offloads them via to_thread."""
    from spec_agent.tools.openspec_tools import openspec_get_status
    from src.tools.background_process import start_background_process
    from src.tools.command_line_allowed_paths import run_command
    from src.tools.file_system_allowed_paths import read_text_file, write_file

    assert not inspect.iscoroutinefunction(run_command)  # nosec B101
    assert not inspect.iscoroutinefunction(write_file)  # nosec B101
    assert not inspect.iscoroutinefunction(read_text_file)  # nosec B101
    assert not inspect.iscoroutinefunction(openspec_get_status)  # nosec B101
    assert not inspect.iscoroutinefunction(start_background_process)  # nosec B101
    assert inspect.iscoroutinefunction(offload_sync_tool(run_command))  # nosec B101
    assert inspect.iscoroutinefunction(offload_sync_tool(write_file))  # nosec B101
    wrapped = offload_sync_tool(start_background_process)
    assert inspect.iscoroutinefunction(wrapped)  # nosec B101


def test_run_sync_passes_through_non_awaitables() -> None:
    from src.tools.executor_client import run_sync

    assert run_sync({"status": "ok"}) == {"status": "ok"}  # nosec B101


@pytest.mark.asyncio
async def test_run_sync_from_running_event_loop_preserves_session() -> None:
    """clone_repository-style sync callers must not see a raw coroutine."""
    from src.tools.executor_client import run_sync
    from src.utils.session_workspace import (
        bind_session_workspace,
        current_session_name,
        release_session_workspace,
    )

    bind_session_workspace("loop-sess")

    async def _inner() -> str:
        return current_session_name() or ""

    try:
        assert run_sync(_inner()) == "loop-sess"  # nosec B101
    finally:
        release_session_workspace()


def test_command_failed_treats_non_string_as_failure() -> None:
    from src.tools.command_line_allowed_paths import command_failed

    async def _not_awaited() -> str:
        return "ok"

    coro = _not_awaited()
    try:
        assert command_failed(coro) is True  # nosec B101
    finally:
        coro.close()
    assert (
        command_failed("Error: No session workspace is bound for this request.") is True
    )  # nosec B101
    assert command_failed("/workspace/exec/s/repo") is False  # nosec B101
