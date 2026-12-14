"""Unit tests for tool-level authorization."""

from __future__ import annotations

import os
import tempfile

import pytest

from src.tools.authz import (
    AgentAuthorizationError,
    _access_permitted,
    check_write_access,
    require_access,
)


class TestAccessPermitted:
    def test_read_tools_allow_read_and_write(self) -> None:
        assert _access_permitted("read", "read")
        assert _access_permitted("write", "read")

    def test_read_tools_deny_access_request_only(self) -> None:
        assert not _access_permitted("access_request", "read")

    def test_access_request_tools_allow_access_request_read_write(self) -> None:
        assert _access_permitted("access_request", "access_request")
        assert _access_permitted("read", "access_request")
        assert _access_permitted("write", "access_request")

    def test_write_tools_deny_read_and_access_request(self) -> None:
        assert not _access_permitted("read", "write")
        assert not _access_permitted("access_request", "write")

    def test_none_denies_all(self) -> None:
        assert not _access_permitted("none", "read")
        assert not _access_permitted("none", "write")
        assert not _access_permitted("none", "access_request")


class TestRequireAccessDecorator:
    @pytest.mark.asyncio
    async def test_access_request_level_blocks_read_guard(self) -> None:
        @require_access(level="read")
        async def read_tool() -> str:
            return "ok"

        with pytest.raises(AgentAuthorizationError):
            with _auth_context("access_request"):
                await read_tool()

    @pytest.mark.asyncio
    async def test_access_request_tool_allows_access_request_level(self) -> None:
        @require_access(level="access_request")
        async def access_request_tool() -> str:
            return "ok"

        with _auth_context("access_request"):
            assert await access_request_tool() == "ok"


class TestEphemeralToolingWriteBypass:
    def test_read_user_may_write_testmu_temp(self) -> None:
        path = os.path.join(tempfile.gettempdir(), "testmu-your-app-x", "package.json")

        @require_access(level="write")
        def write_scaffold(file_path: str) -> str:
            return file_path

        with _auth_context("read"):
            assert write_scaffold(file_path=path) == path  # nosec

    def test_read_user_blocked_for_repo_path(self) -> None:
        @require_access(level="write")
        def write_repo(file_path: str) -> str:
            return file_path

        with pytest.raises(AgentAuthorizationError):
            with _auth_context("read"):
                write_repo(file_path="/srv/repos/my-app/README.md")

    def test_check_write_access_ephemeral_without_auth_context(self) -> None:
        path = os.path.join(
            tempfile.gettempdir(), "testmu-your-app-y", "playwright.config.ts"
        )
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.tools.authz._is_strict_mode", lambda: True)
            check_write_access("write_file", paths=[path])  # should not raise


def _auth_context(access_level: str):
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
        from slack_orchestrator.callbacks.authorization_callback import (
            _auth_context_var,
        )

        token = _auth_context_var.set({"access_level": access_level})
        try:
            yield
        finally:
            _auth_context_var.reset(token)

    return _ctx()
