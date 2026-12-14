"""Tests for discovery_agent error_handling callbacks."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

import discovery_agent.callbacks.error_handling as error_handling
from src.utils.session_workspace import (
    current_session_name,
    release_session_workspace,
)


def _make_tool(name: str = "clone_repository") -> MagicMock:
    tool = MagicMock()
    tool.name = name
    tool.run_async = AsyncMock(return_value="ok")
    return tool


def _make_tool_context(session_id: str = "real-session-123") -> MagicMock:
    ctx = MagicMock()
    ctx.session.id = session_id
    ctx.invocation_id = "inv-1"
    ctx.state = {}
    return ctx


@pytest.mark.asyncio
async def test_tool_wait_for_uses_code_executor_max_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release_session_workspace()
    tool = _make_tool("browser_tool")
    ctx = _make_tool_context()
    monkeypatch.setattr(
        error_handling.settings,
        "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS",
        1800,
    )
    captured: dict[str, float] = {}

    async def _fake_wait_for(awaitable, *, timeout):  # noqa: ANN001
        captured["timeout"] = float(timeout)
        return await awaitable

    monkeypatch.setattr(error_handling.asyncio, "wait_for", _fake_wait_for)

    result = await error_handling.handle_mcp_errors(
        tool,
        {"action": "snapshot"},
        ctx,
    )

    assert "ok" in str(result)  # nosec — spotlight wraps tool strings
    assert captured["timeout"] == 1800.0  # nosec
    release_session_workspace()


def test_redact_args_masks_env_vars_values() -> None:
    redacted = error_handling._redact_args(
        {
            "command": ["npx", "mocha"],
            "env_vars": {
                "TESTMU_USERNAME": "bs-user",
                "TESTMU_ACCESS_KEY": "bs-secret",
            },
        }
    )
    assert redacted["command"] == ["npx", "mocha"]  # nosec
    assert redacted["env_vars"] == {  # nosec
        "TESTMU_USERNAME": "<redacted>",
        "TESTMU_ACCESS_KEY": "<redacted>",
    }


def test_redact_args_masks_access_key_in_write_file_content() -> None:
    redacted = error_handling._redact_args(
        {
            "file_path": "/workspace/home-app/testmu.yml",
            "content": "userName: bs-user\naccessKey: bs-secret\n",
        }
    )
    assert "bs-secret" not in redacted["content"]  # nosec
    assert "accessKey: <redacted>" in redacted["content"]  # nosec


@pytest.mark.asyncio
async def test_load_skill_rejects_an_empty_cache_key() -> None:
    release_session_workspace()
    tool = _make_tool("load_skill")
    ctx = _make_tool_context()

    result = await error_handling.handle_mcp_errors(tool, {}, ctx)

    assert result["error"] == "INVALID_SKILL_NAME"  # nosec
    tool.run_async.assert_not_awaited()
    release_session_workspace()


@pytest.mark.asyncio
async def test_load_skill_does_not_cache_a_mismatched_response_name() -> None:
    release_session_workspace()
    tool = _make_tool("load_skill")
    tool.run_async = AsyncMock(
        return_value={"skill_name": "daily-qa-common", "instructions": "rules"}
    )
    ctx = _make_tool_context()

    result = await error_handling.handle_mcp_errors(
        tool, {"skill_name": "web-discovery"}, ctx
    )

    assert result["error"] == "SKILL_NAME_MISMATCH"  # nosec
    assert "_ctx_skill_cache" not in ctx.state  # nosec
    release_session_workspace()


@pytest.mark.asyncio
async def test_tool_call_removes_legacy_poisoned_cache_entries() -> None:
    release_session_workspace()
    tool = _make_tool("load_skill")
    ctx = _make_tool_context()
    ctx.state = {
        error_handling._SKILL_CACHE_STATE_KEY: {
            "": "stale daily org rules",
            "web-discovery": "current web rules",
        },
        error_handling._FILE_CACHE_STATE_KEY: {
            "daily-qa-common/": {"content": "stale resource"},
            "/tmp/keep.txt:1:0": {"content": "keep"},
        },
    }

    result = await error_handling.handle_mcp_errors(
        tool, {"skill_name": "web-discovery"}, ctx
    )

    assert result["instructions"] == "current web rules"  # nosec
    assert "" not in ctx.state[error_handling._SKILL_CACHE_STATE_KEY]  # nosec
    assert (  # nosec
        "daily-qa-common/" not in ctx.state[error_handling._FILE_CACHE_STATE_KEY]
    )
    assert "/tmp/keep.txt:1:0" in ctx.state[error_handling._FILE_CACHE_STATE_KEY]  # nosec
    tool.run_async.assert_not_awaited()
    release_session_workspace()


@pytest.mark.asyncio
async def test_load_skill_caches_distinct_canonical_skill_names() -> None:
    release_session_workspace()
    tool = _make_tool("load_skill")

    async def load_requested_skill(*, args: dict, tool_context: object) -> dict:
        del tool_context
        skill_name = args["skill_name"]
        return {"skill_name": skill_name, "instructions": f"rules:{skill_name}"}

    tool.run_async = AsyncMock(side_effect=load_requested_skill)
    ctx = _make_tool_context()

    for skill_name in ("web-discovery", "android-discovery"):
        await error_handling.handle_mcp_errors(tool, {"skill_name": skill_name}, ctx)

    cached = ctx.state[error_handling._SKILL_CACHE_STATE_KEY]
    assert cached == {  # nosec
        "web-discovery": "rules:web-discovery",
        "android-discovery": "rules:android-discovery",
    }

    await error_handling.handle_mcp_errors(tool, {"skill_name": "web-discovery"}, ctx)
    assert tool.run_async.call_count == 2  # nosec
    release_session_workspace()


@pytest.mark.asyncio
async def test_binds_session_workspace_when_unbound() -> None:
    release_session_workspace()
    tool = _make_tool()
    ctx = _make_tool_context()

    await error_handling.handle_mcp_errors(tool, {}, ctx)

    assert current_session_name() == "real-session-123"  # nosec
    release_session_workspace()


def test_session_requires_viewport_when_testmu_skill_cached() -> None:
    assert error_handling.session_requires_browser_viewport(  # nosec
        {"_ctx_skill_cache": {"testmu-testing": "…"}}
    )
    assert not error_handling.session_requires_browser_viewport({})  # nosec
    assert error_handling.session_requires_browser_viewport(  # nosec
        {"_ctx_pinned_goal": "Layout check on iPhone 15 Pro Max"}
    )


def test_browser_tool_missing_viewport() -> None:
    assert error_handling.browser_tool_missing_viewport(  # nosec
        {"action": "open", "targetUrl": "https://your-app.com"}
    )
    assert error_handling.browser_tool_missing_viewport(  # nosec
        {"action": "start", "width": 430}
    )
    assert not error_handling.browser_tool_missing_viewport(  # nosec
        {"action": "open", "width": 430, "height": 932}
    )
    assert not error_handling.browser_tool_missing_viewport(  # nosec
        {"action": "snapshot"}
    )


@pytest.mark.asyncio
async def test_blocks_browser_tool_open_without_viewport_when_skill_loaded() -> None:
    release_session_workspace()
    tool = _make_tool("browser_tool")
    ctx = _make_tool_context()
    ctx.state = {
        "_ctx_skill_cache": {"testmu-testing": "skill body"},
    }

    result = await error_handling.handle_mcp_errors(
        tool,
        {"action": "open", "targetUrl": "https://your-app.com"},
        ctx,
    )

    assert result["error"] == "VIEWPORT_REQUIRED"  # nosec
    assert "width=430" in result["message"]  # nosec
    tool.run_async.assert_not_awaited()
    release_session_workspace()


@pytest.mark.asyncio
async def test_allows_browser_tool_open_with_viewport_when_skill_loaded() -> None:
    release_session_workspace()
    tool = _make_tool("browser_tool")
    ctx = _make_tool_context()
    ctx.state = {
        "_ctx_skill_cache": {"testmu-testing": "skill body"},
    }

    result = await error_handling.handle_mcp_errors(
        tool,
        {
            "action": "open",
            "targetUrl": "https://your-app.com",
            "width": 430,
            "height": 932,
        },
        ctx,
    )

    assert result != {"error": "VIEWPORT_REQUIRED"}  # nosec
    tool.run_async.assert_awaited()
    release_session_workspace()


@pytest.mark.asyncio
async def test_allows_browser_tool_open_without_viewport_when_skill_absent() -> None:
    release_session_workspace()
    tool = _make_tool("browser_tool")
    ctx = _make_tool_context()
    ctx.state = {}

    await error_handling.handle_mcp_errors(
        tool,
        {"action": "open", "targetUrl": "https://your-app.com"},
        ctx,
    )

    tool.run_async.assert_awaited()
    release_session_workspace()


@pytest.mark.asyncio
async def test_blocks_mobile_testmu_yml_before_windows_authoring() -> None:
    release_session_workspace()
    tool = _make_tool("write_file")
    ctx = _make_tool_context()
    ctx.state = {
        "_ctx_skill_cache": {"testmu-testing": "skill body"},
    }
    content = (
        'platforms: - deviceName: "iPhone 15 Pro Max" osVersion: "17" '
        "browserName: safari"
    )

    result = await error_handling.handle_mcp_errors(
        tool,
        {
            "file_path": "/workspace/exec/s1/home-app/testmu.yml",
            "content": content,
        },
        ctx,
    )

    assert result["error"] == "AUTHORING_WINDOWS_CHROME_REQUIRED"  # nosec
    tool.run_async.assert_not_awaited()
    release_session_workspace()


@pytest.mark.asyncio
async def test_allows_mobile_yml_after_windows_authoring_flag() -> None:
    release_session_workspace()
    tool = _make_tool("write_file")
    ctx = _make_tool_context()
    ctx.state = {
        "_ctx_skill_cache": {"testmu-testing": "skill body"},
        "_ctx_bs_windows_authoring_ok": True,
    }

    await error_handling.handle_mcp_errors(
        tool,
        {
            "file_path": "/workspace/exec/s1/home-app/testmu.yml",
            "content": (
                "platforms:\n  - deviceName: iPhone 15 Pro Max\n"
                "    osVersion: 17\n    browserName: safari\n"
                "    isRealMobile: true\n"
            ),
        },
        ctx,
    )

    tool.run_async.assert_awaited()
    release_session_workspace()


@pytest.mark.asyncio
async def test_windows_yml_write_sets_authoring_flag() -> None:
    release_session_workspace()
    tool = _make_tool("write_file")
    ctx = _make_tool_context()
    ctx.state = {
        "_ctx_skill_cache": {"testmu-testing": "skill body"},
    }
    windows = (
        "platforms:\n  - os: Windows\n    osVersion: 11\n"
        "    browserName: chrome\n    browserVersion: latest\n"
    )

    await error_handling.handle_mcp_errors(
        tool,
        {
            "file_path": "/workspace/exec/s1/home-app/testmu.yml",
            "content": windows,
        },
        ctx,
    )

    assert ctx.state.get("_ctx_bs_windows_authoring_ok") is True  # nosec
    release_session_workspace()


@pytest.mark.asyncio
async def test_blocks_local_playwright_when_layout_skill_loaded() -> None:
    release_session_workspace()
    tool = _make_tool("run_command")
    ctx = _make_tool_context()
    ctx.state = {
        "_ctx_skill_cache": {"testmu-testing": "skill body"},
    }

    result = await error_handling.handle_mcp_errors(
        tool,
        {
            "command": [
                "npx",
                "playwright",
                "test",
                "playwright/tests/x.spec.ts",
                "--project=chromium",
            ],
            "working_directory": "/workspace/exec/s1/home-app",
        },
        ctx,
    )

    assert result["error"] == "LOCAL_PLAYWRIGHT_BLOCKED"  # nosec
    tool.run_async.assert_not_awaited()
    release_session_workspace()


@pytest.mark.asyncio
async def test_blocks_run_playwright_script_when_layout_skill_loaded() -> None:
    release_session_workspace()
    tool = _make_tool("run_playwright_script")
    ctx = _make_tool_context()
    ctx.state = {
        "_ctx_skill_cache": {"testmu-testing": "skill body"},
    }

    result = await error_handling.handle_mcp_errors(tool, {}, ctx)

    assert result["error"] == "LOCAL_PLAYWRIGHT_BLOCKED"  # nosec
    tool.run_async.assert_not_awaited()
    release_session_workspace()


@pytest.mark.asyncio
async def test_load_skill_resource_caches_full_content_and_serves_from_cache() -> None:
    """load_skill_resource results must be cached in full (not truncated).

    Without this, a reference doc like reporting.md only survives context
    compression as a 1500-char summarizer excerpt, silently dropping any
    instruction past that cutoff — e.g. the requirement to include the
    bughunt Slack channel name/link in the written bug report.
    """
    release_session_workspace()
    long_content = ("filler " * 400) + "include the Slack channel link here"
    assert len(long_content) > 1500  # nosec — must exceed the excerpt cutoff
    tool = _make_tool("load_skill_resource")
    tool.run_async = AsyncMock(
        return_value={
            "skill_name": "daily-qa-common",
            "file_path": "references/reporting.md",
            "content": long_content,
        }
    )
    ctx = _make_tool_context()

    result = await error_handling.handle_mcp_errors(
        tool,
        {
            "skill_name": "daily-qa-common",
            "file_path": "references/reporting.md",
        },
        ctx,
    )

    assert "include the Slack channel link here" in str(result)  # nosec
    cache = ctx.state[error_handling._FILE_CACHE_STATE_KEY]
    cache_key = "daily-qa-common/references/reporting.md"
    assert cache[cache_key]["content"] == long_content  # nosec

    # Second call with the same args must be served from cache, not re-run.
    tool.run_async.reset_mock()
    result2 = await error_handling.handle_mcp_errors(
        tool,
        {
            "skill_name": "daily-qa-common",
            "file_path": "references/reporting.md",
        },
        ctx,
    )
    tool.run_async.assert_not_awaited()
    assert "include the Slack channel link here" in str(result2)  # nosec
    release_session_workspace()


@pytest.mark.asyncio
async def test_load_skill_resource_caches_distinct_canonical_file_paths() -> None:
    release_session_workspace()
    tool = _make_tool("load_skill_resource")

    async def load_requested_resource(*, args: dict, tool_context: object) -> dict:
        del tool_context
        return {
            "skill_name": args["skill_name"],
            "file_path": args["file_path"],
            "content": f"content:{args['file_path']}",
        }

    tool.run_async = AsyncMock(side_effect=load_requested_resource)
    ctx = _make_tool_context()

    for file_path in ("references/reporting.md", "references/signup.md"):
        await error_handling.handle_mcp_errors(
            tool,
            {"skill_name": "web-discovery", "file_path": file_path},
            ctx,
        )

    cached = ctx.state[error_handling._FILE_CACHE_STATE_KEY]
    assert set(cached) == {  # nosec
        "web-discovery/references/reporting.md",
        "web-discovery/references/signup.md",
    }

    await error_handling.handle_mcp_errors(
        tool,
        {
            "skill_name": "web-discovery",
            "file_path": "references/reporting.md",
        },
        ctx,
    )
    assert tool.run_async.call_count == 2  # nosec
    release_session_workspace()


@pytest.mark.asyncio
async def test_load_skill_resource_rejects_mismatched_response_identity() -> None:
    release_session_workspace()
    tool = _make_tool("load_skill_resource")
    tool.run_async = AsyncMock(
        return_value={
            "skill_name": "daily-qa-common",
            "file_path": "references/reporting.md",
            "content": "wrong resource",
        }
    )
    ctx = _make_tool_context()

    result = await error_handling.handle_mcp_errors(
        tool,
        {
            "skill_name": "web-discovery",
            "file_path": "references/signup.md",
        },
        ctx,
    )

    assert result["error"] == "SKILL_RESOURCE_MISMATCH"  # nosec
    assert error_handling._FILE_CACHE_STATE_KEY not in ctx.state  # nosec
    release_session_workspace()


@pytest.mark.asyncio
async def test_browser_save_path_invalidates_cached_file_read() -> None:
    release_session_workspace()
    tool = _make_tool("browser_tool")
    tool.run_async = AsyncMock(return_value={"ok": True})
    ctx = _make_tool_context()
    ctx.state = {
        error_handling._FILE_CACHE_STATE_KEY: {
            "/tmp/capture.txt:1:0": {"content": "old capture"},
            "web-discovery/references/reporting.md": {"content": "keep"},
        }
    }

    await error_handling.handle_mcp_errors(
        tool,
        {"action": "snapshot", "savePath": "/tmp/capture.txt"},
        ctx,
    )

    cache = ctx.state[error_handling._FILE_CACHE_STATE_KEY]
    assert "/tmp/capture.txt:1:0" not in cache  # nosec
    assert "web-discovery/references/reporting.md" in cache  # nosec
    release_session_workspace()


@pytest.mark.asyncio
async def test_blocks_testmu_sdk_when_geo_in_file_cache() -> None:
    release_session_workspace()
    tool = _make_tool("run_command")
    ctx = _make_tool_context()
    clone = "/workspace/exec/s1/home-app"
    ctx.state = {
        "_ctx_skill_cache": {"testmu-testing": "skill body"},
        "_ctx_file_cache": {
            f"{clone}/playwright.config.ts:1:0": {
                "content": (
                    "export default { use: { geolocation: { latitude: 0, longitude: 0 }, "
                    "permissions: ['geolocation'] } };"
                )
            }
        },
    }

    result = await error_handling.handle_mcp_errors(
        tool,
        {
            "command": [
                "npx",
                "hyperexecute",
                "playwright",
                "test",
                "playwright/tests/",
            ],
            "working_directory": clone,
        },
        ctx,
    )

    assert result["error"] == "GEOLOCATION_STRIP_REQUIRED"  # nosec
    assert "geolocation_strip_required" in result["message"]  # nosec
    tool.run_async.assert_not_awaited()
    release_session_workspace()
