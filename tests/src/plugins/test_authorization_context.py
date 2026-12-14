"""AuthorizationContextPlugin restores write access before tools run."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import structlog.contextvars

from slack_orchestrator.callbacks.authorization_callback import (
    _auth_context_var,
    clear_authorization_context,
    set_authorization_context,
)
from src.config.settings import settings
from src.logging import clear_log_context
from src.plugins.authorization_context import AuthorizationContextPlugin
from src.tools.authz import AgentAuthorizationError, check_write_access
from src.utils.session_workspace import (
    bind_session_workspace,
    release_session_workspace,
)


@pytest.fixture(autouse=True)
def _clear_auth_and_workspace() -> None:
    clear_authorization_context()
    release_session_workspace()
    clear_log_context()
    yield
    clear_authorization_context()
    release_session_workspace()
    clear_log_context()


@pytest.mark.asyncio
async def test_plugin_rehydrates_write_access_when_contextvar_dropped() -> None:
    """CI/Slack set auth in LRU; ContextVar can drop on delegated tool paths."""
    session_id = "auth-plugin-session"
    set_authorization_context(
        allowed_agents=["issue_to_pr_agent"],
        user_email="ci@users.noreply.github.com",
        access_level="write",
        session_id=session_id,
    )
    _auth_context_var.set(None)

    plugin = AuthorizationContextPlugin()
    ctx = MagicMock()
    ctx.session.id = session_id

    result = await plugin.before_tool_callback(
        tool=MagicMock(),
        tool_args={},
        tool_context=ctx,
    )

    assert result is None  # nosec
    with patch("src.tools.authz._is_strict_mode", return_value=True):
        check_write_access("create_pull_request")  # must not raise


@pytest.mark.asyncio
async def test_plugin_grants_dev_write_when_workspace_already_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SessionWorkspacePlugin binds first; auth fallback must still run."""
    monkeypatch.setattr(settings, "ADK_WEB_DEV_AUTH", True)
    session_id = "adk-web-session"
    bind_session_workspace(session_id)

    plugin = AuthorizationContextPlugin()
    ctx = MagicMock()
    ctx.session.id = session_id

    await plugin.before_tool_callback(
        tool=MagicMock(),
        tool_args={},
        tool_context=ctx,
    )

    with patch("src.tools.authz._is_strict_mode", return_value=True):
        check_write_access("create_pull_request")  # must not raise


@pytest.mark.asyncio
async def test_plugin_does_not_grant_write_without_dev_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Outside adk-web, a missing auth context must fail closed, not grant write."""
    monkeypatch.setattr(settings, "ADK_WEB_DEV_AUTH", False)
    session_id = "prod-session-lost-context"
    bind_session_workspace(session_id)

    plugin = AuthorizationContextPlugin()
    ctx = MagicMock()
    ctx.session.id = session_id

    await plugin.before_tool_callback(
        tool=MagicMock(),
        tool_args={},
        tool_context=ctx,
    )

    with (
        patch("src.tools.authz._is_strict_mode", return_value=True),
        pytest.raises(AgentAuthorizationError),
    ):
        check_write_access("create_pull_request")


@pytest.mark.asyncio
async def test_plugin_restores_log_session_id_when_contextvar_dropped() -> None:
    """Entrypoint bind can drop; before-tool must rehydrate session_id for logs."""
    session_id = "log-plugin-session"
    clear_log_context()

    plugin = AuthorizationContextPlugin()
    ctx = MagicMock()
    ctx.session.id = session_id

    await plugin.before_tool_callback(
        tool=MagicMock(),
        tool_args={},
        tool_context=ctx,
    )

    assert (  # nosec
        structlog.contextvars.get_contextvars().get("session_id") == session_id
    )
