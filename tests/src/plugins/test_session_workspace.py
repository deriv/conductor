"""Tests for SessionWorkspacePlugin."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.plugins.session_workspace import SessionWorkspacePlugin
from src.utils.session_workspace import current_session_name, release_session_workspace


@pytest.mark.asyncio
async def test_plugin_binds_workspace_when_unbound() -> None:
    release_session_workspace()
    plugin = SessionWorkspacePlugin()
    ctx = MagicMock()
    ctx.session.id = "plugin-session"

    result = await plugin.before_tool_callback(
        tool=MagicMock(),
        tool_args={},
        tool_context=ctx,
    )

    assert result is None  # nosec
    assert current_session_name() == "plugin-session"  # nosec
    release_session_workspace()
