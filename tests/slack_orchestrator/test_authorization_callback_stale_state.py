"""Auth must follow the current request, not stale session state in shared threads."""

import asyncio
from unittest.mock import Mock, patch

from slack_orchestrator.callbacks.authorization_callback import (
    _auth_context_var,
    authorization_callback,
    bind_dev_authorization_if_unbound,
    clear_authorization_context,
    set_authorization_context,
)
from src.config.settings import settings


class TestAuthorizationCallbackStaleSessionState:
    """Shared Slack thread sessions must not reuse a prior participant's auth."""

    def setup_method(self) -> None:
        clear_authorization_context()

    def teardown_method(self) -> None:
        clear_authorization_context()

    def test_contextvar_overrides_stale_session_state(self) -> None:
        """A later authorized user in the same thread must not inherit access_request."""
        thread_ts = "1111111111.000001"
        callback_context = Mock()
        callback_context.state = {
            "auth_context": {
                "allowed_agents": ["slack_orchestrator"],
                "user_email": "first.user@example.com",
                "access_level": "access_request",
            }
        }
        callback_context.agent = Mock(name="engineer_manager")
        callback_context.agent.name = "engineer_manager"

        set_authorization_context(
            allowed_agents="all",
            user_email="alice@example.com",
            access_level="write",
            session_id=thread_ts,
        )

        with patch(
            "slack_orchestrator.callbacks.authorization_callback.settings"
        ) as mock_settings:
            mock_settings.ORCHESTRATOR_AGENT_NAME = "engineer_manager"
            asyncio.run(authorization_callback(callback_context, Mock()))

        assert callback_context.state["auth_context"]["user_email"] == (
            "alice@example.com"
        )  # nosec
        assert callback_context.state["auth_context"]["access_level"] == "write"  # nosec

    def test_stale_access_request_blocks_subagent_delegation(self) -> None:
        """Without the fix, a write user would be blocked by a prior access_request turn."""
        thread_ts = "1111111111.000002"
        callback_context = Mock()
        callback_context.state = {
            "auth_context": {
                "allowed_agents": ["slack_orchestrator"],
                "user_email": "first.user@example.com",
                "access_level": "access_request",
            }
        }
        callback_context.agent = Mock()
        callback_context.agent.name = "release_automation_agent"

        set_authorization_context(
            allowed_agents="all",
            user_email="alice@example.com",
            access_level="write",
            session_id=thread_ts,
        )

        with patch(
            "slack_orchestrator.callbacks.authorization_callback.settings"
        ) as mock_settings:
            mock_settings.ORCHESTRATOR_AGENT_NAME = "engineer_manager"
            mock_settings.AGENT_NAME_MAP = {
                "release_automation_agent": "release_automation",
            }
            asyncio.run(authorization_callback(callback_context, Mock()))

    def test_stale_state_used_when_no_fresh_context(self) -> None:
        """Session state remains a fallback when no per-request auth was set."""
        callback_context = Mock()
        stale = {
            "allowed_agents": ["slack_orchestrator"],
            "user_email": "cached@example.com",
            "access_level": "read",
        }
        callback_context.state = {"auth_context": stale}
        callback_context.agent = Mock()
        callback_context.agent.name = "engineer_manager"

        with patch(
            "slack_orchestrator.callbacks.authorization_callback.settings"
        ) as mock_settings:
            mock_settings.ORCHESTRATOR_AGENT_NAME = "engineer_manager"
            asyncio.run(authorization_callback(callback_context, Mock()))

        assert callback_context.state["auth_context"] == stale  # nosec

    def test_lru_used_when_only_thread_contextvar_is_set(self) -> None:
        """LRU lookup must follow _current_thread_id_context when session.id is missing."""
        thread_ts = "1111111111.000003"
        callback_context = Mock()
        callback_context.state = {
            "auth_context": {
                "allowed_agents": ["slack_orchestrator"],
                "user_email": "first.user@example.com",
                "access_level": "access_request",
            }
        }
        callback_context.agent = Mock()
        callback_context.agent.name = "engineer_manager"

        set_authorization_context(
            allowed_agents="all",
            user_email="bob@example.com",
            access_level="write",
            session_id=thread_ts,
        )
        _auth_context_var.set(None)

        with patch(
            "slack_orchestrator.callbacks.authorization_callback.settings"
        ) as mock_settings:
            mock_settings.ORCHESTRATOR_AGENT_NAME = "engineer_manager"
            asyncio.run(authorization_callback(callback_context, Mock()))

        assert callback_context.state["auth_context"]["user_email"] == (
            "bob@example.com"
        )  # nosec
        assert callback_context.state["auth_context"]["access_level"] == "write"  # nosec

    def test_stale_access_request_not_reused_for_slack_thread_session(self) -> None:
        """Shared-thread session state must not override missing LRU for a real thread id."""
        thread_ts = "1111111111.000004"
        callback_context = Mock()
        callback_context._invocation_context = Mock()
        callback_context._invocation_context.session = Mock(id=thread_ts)
        callback_context.state = {
            "auth_context": {
                "allowed_agents": ["slack_orchestrator"],
                "user_email": "first.user@example.com",
                "access_level": "access_request",
            }
        }
        callback_context.agent = Mock()
        callback_context.agent.name = "engineer_manager"

        with patch(
            "slack_orchestrator.callbacks.authorization_callback.settings"
        ) as mock_settings:
            mock_settings.ORCHESTRATOR_AGENT_NAME = "engineer_manager"
            asyncio.run(authorization_callback(callback_context, Mock()))

        assert callback_context.state.get("auth_context") is None  # nosec


class TestBindDevAuthorizationIfUnbound:
    def setup_method(self) -> None:
        clear_authorization_context()

    def teardown_method(self) -> None:
        clear_authorization_context()

    def test_sets_write_access_for_adk_web_fallback(self, monkeypatch) -> None:
        monkeypatch.setattr(settings, "ADK_WEB_DEV_AUTH", True)
        bind_dev_authorization_if_unbound("adk-session-1")
        ctx = _auth_context_var.get()
        assert ctx is not None  # nosec
        assert ctx["access_level"] == "write"  # nosec
        assert ctx["allowed_agents"] == "all"  # nosec

    def test_does_not_override_existing_context(self) -> None:
        set_authorization_context(
            allowed_agents=["slack_orchestrator"],
            user_email="user@example.com",
            access_level="read",
            session_id="adk-session-2",
        )
        bind_dev_authorization_if_unbound("adk-session-2")
        ctx = _auth_context_var.get()
        assert ctx["access_level"] == "read"  # nosec

    def test_no_grant_when_dev_auth_disabled(self, monkeypatch) -> None:
        # Production default: a lost/missing auth context must stay unbound so
        # AUTHZ_STRICT_MODE denies write tools instead of granting them.
        monkeypatch.setattr(settings, "ADK_WEB_DEV_AUTH", False)
        bind_dev_authorization_if_unbound("adk-session-3")
        assert _auth_context_var.get() is None  # nosec
