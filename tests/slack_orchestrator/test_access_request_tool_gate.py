"""Tests for access_request-only tool allowlist enforcement."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from slack_orchestrator.callbacks.authorization_callback import (
    check_access_request_tool_allowlist,
    clear_authorization_context,
    make_access_request_tool_gate,
    set_authorization_context,
)


class TestAccessRequestToolGate:
    def setup_method(self) -> None:
        clear_authorization_context()

    def teardown_method(self) -> None:
        clear_authorization_context()

    def test_blocks_non_allowlisted_tool_for_access_request_user(self) -> None:
        set_authorization_context(
            allowed_agents=["slack_orchestrator"],
            user_email="new@example.com",
            access_level="access_request",
            session_id="sess-1",
        )
        tool = MagicMock()
        tool.name = "fetch_slack_thread"
        blocked = check_access_request_tool_allowlist(tool)
        assert blocked is not None
        assert blocked["error"] == "ACCESS_DENIED"

    def test_allows_create_conductor_access_request(self) -> None:
        set_authorization_context(
            allowed_agents=["slack_orchestrator"],
            user_email="new@example.com",
            access_level="access_request",
            session_id="sess-1",
        )
        tool = MagicMock()
        tool.name = "create_conductor_access_request"
        assert check_access_request_tool_allowlist(tool) is None

    def test_read_user_not_blocked(self) -> None:
        set_authorization_context(
            allowed_agents=["slack_orchestrator"],
            user_email="reader@example.com",
            access_level="read",
            session_id="sess-2",
        )
        tool = MagicMock()
        tool.name = "fetch_slack_thread"
        assert check_access_request_tool_allowlist(tool) is None

    @pytest.mark.asyncio
    async def test_chained_gate_skips_base_handler_when_blocked(self) -> None:
        set_authorization_context(
            allowed_agents=["slack_orchestrator"],
            user_email="new@example.com",
            access_level="access_request",
            session_id="sess-3",
        )
        base = AsyncMock(return_value={"ok": True})
        chained = make_access_request_tool_gate(base)
        tool = MagicMock()
        tool.name = "get_current_date"
        result = await chained(tool, {}, MagicMock())
        assert result["error"] == "ACCESS_DENIED"
        base.assert_not_called()
