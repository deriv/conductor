"""Test authorization filtering of sub-agents in slack orchestrator."""

import asyncio
from unittest.mock import Mock, patch

import pytest

from slack_orchestrator.callbacks.authorization_callback import (
    clear_authorization_context,
    set_authorization_context,
)


class TestSubAgentFiltering:
    """Test that sub-agents are dynamically filtered based on user access."""

    def setup_method(self) -> None:
        """Set up test fixtures."""
        # Clear any existing auth context
        clear_authorization_context()

    def teardown_method(self) -> None:
        """Clean up after tests."""
        clear_authorization_context()

    def test_full_access_user_sees_all_agents(self) -> None:
        """Test that users with full access see all sub-agents."""
        # Set up full access context
        test_session_id = "test_session_1"
        set_authorization_context(
            allowed_agents="all",
            user_email="admin@example.com",
            access_level="write",
            session_id=test_session_id,
        )

        # Create mock callback context and llm request
        mock_agent = Mock()
        mock_agent.name = "engineer_manager"
        mock_agent._sub_agents = [
            Mock(name="business_rules_agent"),
            Mock(name="business_rules_readonly_agent"),
            Mock(name="code_review_agent"),
            Mock(name="security_review_agent"),
            Mock(name="api_builder_agent"),
        ]
        for sub_agent, name in zip(
            mock_agent._sub_agents,
            [
                "business_rules_agent",
                "business_rules_readonly_agent",
                "code_review_agent",
                "security_review_agent",
                "api_builder_agent",
            ],
            strict=True,
        ):
            sub_agent.name = name

        callback_context = Mock()
        callback_context.agent = mock_agent
        callback_context.session_id = test_session_id
        callback_context.state = {}

        llm_request = Mock()
        llm_request.config = Mock()
        llm_request.config.system_instruction = "Test instruction"

        # Import and call the callback
        from slack_orchestrator.agent import combined_before_model_callback

        with patch(
            "slack_orchestrator.agent._ORCHESTRATOR_SUB_AGENTS",
            mock_agent._sub_agents,
        ):
            asyncio.run(combined_before_model_callback(callback_context, llm_request))

        # Assert all sub-agents are still present
        assert len(mock_agent._sub_agents) == 5  # nosec
        assert all(
            agent.name
            in [
                "business_rules_agent",
                "business_rules_readonly_agent",
                "code_review_agent",
                "security_review_agent",
                "api_builder_agent",
            ]
            for agent in mock_agent._sub_agents
        )  # nosec

    def test_read_only_user_sees_only_allowed_agents(self) -> None:
        """Test that read-only users only see allowed agents."""
        # Set up read-only access context
        test_session_id = "test_session_2"
        set_authorization_context(
            allowed_agents=["business_read_only", "slack_orchestrator"],
            user_email="readonly@example.com",
            access_level="read",
            session_id=test_session_id,
        )

        # Create mock sub-agents with proper names
        business_rules_agent = Mock()
        business_rules_agent.name = "business_rules_agent"

        business_readonly_agent = Mock()
        business_readonly_agent.name = "business_rules_readonly_agent"

        code_reviewer_agent = Mock()
        code_reviewer_agent.name = "code_review_agent"

        security_review_agent = Mock()
        security_review_agent.name = "security_review_agent"

        api_builder_agent = Mock()
        api_builder_agent.name = "api_builder_agent"

        # Create mock orchestrator agent
        mock_agent = Mock()
        mock_agent.name = "engineer_manager"
        mock_agent._sub_agents = [
            business_rules_agent,
            business_readonly_agent,
            code_reviewer_agent,
            security_review_agent,
            api_builder_agent,
        ]

        callback_context = Mock()
        callback_context.agent = mock_agent
        callback_context.session_id = test_session_id
        callback_context.state = {}

        llm_request = Mock()
        llm_request.config = Mock()
        llm_request.config.system_instruction = "Test instruction"

        # Mock the AGENT_NAME_MAP
        with patch("slack_orchestrator.agent.settings") as mock_settings:
            mock_settings.ORCHESTRATOR_AGENT_NAME = "engineer_manager"
            mock_settings.AGENT_NAME_MAP = {
                "business_rules_agent": "business_rules",
                "business_rules_readonly_agent": "business_read_only",
                "code_review_agent": "code_reviewer",
                "security_review_agent": "security_reviewer",
                "api_builder_agent": "api_builder",
            }

            # Import and call the callback
            from slack_orchestrator.agent import combined_before_model_callback

            asyncio.run(combined_before_model_callback(callback_context, llm_request))

        # Assert only the read-only agent is present
        assert len(mock_agent._sub_agents) == 1  # nosec
        assert mock_agent._sub_agents[0].name == "business_rules_readonly_agent"  # nosec

    def test_empty_allowed_agents_denies_orchestrator_access(self) -> None:
        """Test that users with no allowed agents are denied access."""
        from slack_orchestrator.callbacks.authorization_callback import (
            AgentAuthorizationError,
        )

        # Set up context with empty allowed agents
        test_session_id = "test_session_3"
        set_authorization_context(
            allowed_agents=[],
            user_email="noone@example.com",
            access_level="read",
            session_id=test_session_id,
        )

        # Create mock sub-agents
        mock_agent = Mock()
        mock_agent.name = "engineer_manager"
        mock_agent._sub_agents = [
            Mock(name="business_rules_agent"),
            Mock(name="business_rules_readonly_agent"),
        ]

        callback_context = Mock()
        callback_context.agent = mock_agent
        callback_context.session_id = test_session_id
        callback_context.state = {}

        llm_request = Mock()
        llm_request.config = Mock()
        llm_request.config.system_instruction = "Test instruction"

        # Mock the AGENT_NAME_MAP
        with patch("slack_orchestrator.agent.settings") as mock_settings:
            mock_settings.ORCHESTRATOR_AGENT_NAME = "engineer_manager"
            mock_settings.AGENT_NAME_MAP = {
                "business_rules_agent": "business_rules",
                "business_rules_readonly_agent": "business_read_only",
            }

            # Import and call the callback
            from slack_orchestrator.agent import combined_before_model_callback

            with pytest.raises(AgentAuthorizationError):
                asyncio.run(
                    combined_before_model_callback(callback_context, llm_request)
                )

    def test_sub_agent_access_blocked_for_unauthorized_user(self) -> None:
        """Test that unauthorized users cannot access non-read-only sub-agents."""
        from slack_orchestrator.callbacks.authorization_callback import (
            AgentAuthorizationError,
        )

        # Set up read-only access context
        test_session_id = "test_session_4"
        set_authorization_context(
            allowed_agents=["business_read_only"],
            user_email="readonly@example.com",
            access_level="read",
            session_id=test_session_id,
        )

        # Create mock sub-agent (write-access agent)
        mock_agent = Mock()
        mock_agent.name = "business_rules_agent"

        callback_context = Mock()
        callback_context.agent = mock_agent
        callback_context.session_id = test_session_id
        callback_context.state = {}

        llm_request = Mock()

        # Mock the settings
        with patch("slack_orchestrator.agent.settings") as mock_settings:
            mock_settings.ORCHESTRATOR_AGENT_NAME = "engineer_manager"
            mock_settings.AGENT_NAME_MAP = {
                "business_rules_agent": "business_rules",
            }

            # Import and call the callback
            from slack_orchestrator.agent import combined_before_model_callback

            # Should raise AgentAuthorizationError
            with pytest.raises(AgentAuthorizationError) as exc_info:
                asyncio.run(
                    combined_before_model_callback(callback_context, llm_request)
                )

            # Verify error message
            assert "Access denied" in str(exc_info.value)  # nosec
            assert "business_rules" in str(exc_info.value)  # nosec

    def test_authorization_instructions_injected_for_limited_access(self) -> None:
        """Test that authorization instructions are injected for users with limited access."""
        # Set up read-only access context
        test_session_id = "test_session_5"
        set_authorization_context(
            allowed_agents=["business_read_only", "slack_orchestrator"],
            user_email="readonly@example.com",
            access_level="read",
            session_id=test_session_id,
        )

        # Create mock orchestrator agent
        mock_agent = Mock()
        mock_agent.name = "engineer_manager"
        mock_agent._sub_agents = []

        callback_context = Mock()
        callback_context.agent = mock_agent
        callback_context.session_id = test_session_id
        callback_context.state = {}

        llm_request = Mock()
        llm_request.config = Mock()
        llm_request.config.system_instruction = "Original instruction"

        # Mock the settings
        with patch("slack_orchestrator.agent.settings") as mock_settings:
            mock_settings.ORCHESTRATOR_AGENT_NAME = "engineer_manager"
            mock_settings.AGENT_NAME_MAP = {
                "business_rules_readonly_agent": "business_read_only",
            }
            mock_settings.ORCHESTRATOR_READ_ONLY_AGENTS = {
                "business_read_only": "Business Rules Analyst (Read-Only)",
            }

            # Import and call the callback
            from slack_orchestrator.agent import combined_before_model_callback

            asyncio.run(combined_before_model_callback(callback_context, llm_request))

        # Assert authorization instructions were prepended
        updated_instruction = llm_request.config.system_instruction
        assert "USER ACCESS RESTRICTIONS" in updated_instruction  # nosec
        assert "read access" in updated_instruction  # nosec
        assert "Original instruction" in updated_instruction  # nosec

    def test_no_filtering_when_no_auth_context(self) -> None:
        """Test that no filtering occurs when auth context is not set."""
        # Don't set any auth context

        # Create mock agent
        mock_agent = Mock()
        mock_agent.name = "engineer_manager"
        original_sub_agents = [
            Mock(name="business_rules_agent"),
            Mock(name="business_rules_readonly_agent"),
        ]
        mock_agent._sub_agents = original_sub_agents.copy()

        callback_context = Mock()
        callback_context.agent = mock_agent
        callback_context.session_id = "test_session_no_auth"
        callback_context.state = {}

        llm_request = Mock()
        llm_request.config = Mock()
        llm_request.config.system_instruction = "Test instruction"

        # Import and call the callback
        from slack_orchestrator.agent import combined_before_model_callback

        asyncio.run(combined_before_model_callback(callback_context, llm_request))

        # Assert sub-agents list is unchanged
        assert len(mock_agent._sub_agents) == 2  # nosec
        assert mock_agent._sub_agents == original_sub_agents  # nosec

    def test_write_user_restores_singleton_after_limited_access_turn(self) -> None:
        """Write users must undo prior access_request/read narrowing on the singleton."""
        full_catalog = [Mock(name=f"agent_{i}") for i in range(5)]
        mock_agent = Mock()
        mock_agent.name = "engineer_manager"
        mock_agent._sub_agents = [Mock(name="slack_orchestrator_only")]
        mock_agent._instruction = "filtered for access_request"

        set_authorization_context(
            allowed_agents="all",
            user_email="bob@example.com",
            access_level="write",
            session_id="shared_slack_thread",
        )

        callback_context = Mock()
        callback_context.agent = mock_agent
        callback_context.state = {}

        llm_request = Mock()
        llm_request.config = Mock()
        llm_request.config.system_instruction = ""

        with (
            patch("slack_orchestrator.agent._ORCHESTRATOR_SUB_AGENTS", full_catalog),
            patch("slack_orchestrator.agent.settings") as mock_settings,
        ):
            from slack_orchestrator.agent import (
                AGENT_INSTRUCTION,
                combined_before_model_callback,
            )

            mock_settings.ORCHESTRATOR_AGENT_NAME = "engineer_manager"
            asyncio.run(combined_before_model_callback(callback_context, llm_request))

        assert len(mock_agent._sub_agents) == len(full_catalog)  # nosec
        assert mock_agent._instruction == AGENT_INSTRUCTION  # nosec
        assert "ACCESS REQUEST ONLY" not in (  # nosec
            llm_request.config.system_instruction or ""
        )
