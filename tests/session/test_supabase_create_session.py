"""create_session treats a unique-constraint race as already-exists."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from google.adk.errors.already_exists_error import AlreadyExistsError
from postgrest.exceptions import APIError as PostgRESTAPIError

from src.session.supabase import SupabaseSessionService


def _empty() -> MagicMock:
    res = MagicMock()
    res.data = []
    return res


def _rows(data: list[dict]) -> MagicMock:
    res = MagicMock()
    res.data = data
    return res


def _eq_chain(result: MagicMock) -> MagicMock:
    builder = MagicMock()
    builder.eq = MagicMock(return_value=builder)
    builder.execute = MagicMock(return_value=result)
    return builder


@pytest.mark.asyncio
async def test_create_session_maps_insert_unique_violation_to_already_exists() -> None:
    service = SupabaseSessionService(
        supabase_url="https://test.supabase.co",
        supabase_api_key="test-key",
    )
    service._tables_prepared = True

    sessions_select = _eq_chain(_empty())
    sessions_insert = MagicMock()
    sessions_insert.execute.side_effect = PostgRESTAPIError(
        {
            "message": 'duplicate key value violates unique constraint "storage_sessions_pkey"',
            "code": "23505",
            "hint": None,
            "details": "Key (app_name, user_email, id)=(slack_orchestrator, thread-x, 1) already exists.",
        }
    )
    sessions_table = MagicMock()
    sessions_table.select.return_value = sessions_select
    sessions_table.insert.return_value = sessions_insert

    apps_table = MagicMock()
    apps_table.select.return_value = _eq_chain(
        _rows([{"app_name": "slack_orchestrator"}])
    )

    state_row = {
        "app_name": "slack_orchestrator",
        "user_email": "thread-C0000000046",
        "state": {},
    }
    app_states = MagicMock()
    app_states.select.return_value = _eq_chain(_rows([state_row]))
    user_states = MagicMock()
    user_states.select.return_value = _eq_chain(_rows([state_row]))

    def table(name: str) -> MagicMock:
        return {
            "storage_sessions": sessions_table,
            "storage_apps": apps_table,
            "storage_app_states": app_states,
            "storage_user_states": user_states,
        }[name]

    client = MagicMock()
    client.table.side_effect = table
    service.supabase_client = client

    with pytest.raises(AlreadyExistsError, match="1789053289.050229"):
        await service.create_session(
            app_name="slack_orchestrator",
            user_id="thread-C0000000046",
            session_id="1789053289.050229",
        )

    assert sessions_insert.execute.call_count == 1  # nosec
