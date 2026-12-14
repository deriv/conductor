"""Tests for create_conductor_access_request tool requestee resolution."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from slack_orchestrator.callbacks import (
    clear_authorization_context,
    set_authorization_context,
)
from src.tools.access_request_tool import create_conductor_access_request


class TestCreateIcoreAccessRequestTool:
    _ALICE = "U012ALICE01"
    _CAROL = "U012CAROL01"

    def setup_method(self) -> None:
        clear_authorization_context()

    def teardown_method(self) -> None:
        clear_authorization_context()

    def test_proxy_requestee_from_conversation_mention(self) -> None:
        set_authorization_context(
            allowed_agents=["slack_orchestrator"],
            user_email="user@your-domain.com",
            access_level="access_request",
            session_id="sess-1",
            slack_user_id=self._ALICE,
            user_message=(
                f"Requesting for your access <@{self._CAROL}>\n"
                "View partner portal rules in GoRules"
            ),
        )
        with patch(
            "src.tools.access_request_tool.create_conductor_access_request_record",
            new_callable=MagicMock,
        ) as mock_create:
            mock_create.return_value = type(
                "Req",
                (),
                {
                    "requestee": f"<@{self._CAROL}>",
                    "access_level": "read",
                    "id": "req-1",
                },
            )()
            result = create_conductor_access_request(
                requestee="me",
                access_level="read",
                reason="View GoRules partner rules",
            )
        assert "Submitted Conductor access request" in result
        mock_create.assert_called_once()
        assert mock_create.call_args.kwargs["requestee"] == f"<@{self._CAROL}>"

    def test_proxy_requestee_from_explicit_request_for_phrasing(self) -> None:
        set_authorization_context(
            allowed_agents=["slack_orchestrator"],
            user_email="user@your-domain.com",
            access_level="access_request",
            session_id="sess-3",
            slack_user_id=self._ALICE,
            user_message=f"please request conductor read access for <@{self._CAROL}>",
        )
        with patch(
            "src.tools.access_request_tool.create_conductor_access_request_record",
            new_callable=MagicMock,
        ) as mock_create:
            mock_create.return_value = type(
                "Req",
                (),
                {
                    "requestee": f"<@{self._CAROL}>",
                    "access_level": "read",
                    "id": "req-2",
                },
            )()
            result = create_conductor_access_request(
                requestee="user@your-domain.com",
                access_level="read",
            )
        assert "Submitted Conductor access request" in result
        assert mock_create.call_args.kwargs["requestee"] == f"<@{self._CAROL}>"

    def test_access_request_only_blocks_unmentioned_third_party(self) -> None:
        set_authorization_context(
            allowed_agents=["slack_orchestrator"],
            user_email="user@your-domain.com",
            access_level="access_request",
            session_id="sess-2",
            slack_user_id=self._ALICE,
            user_message="request access for me",
        )
        result = create_conductor_access_request(
            requestee="<@U012OTHER01>",
            access_level="read",
        )
        assert "without Conductor access" in result
