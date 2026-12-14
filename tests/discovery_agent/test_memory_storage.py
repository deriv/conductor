"""Unit tests for discovery_agent.memory_storage scoped app state writes."""

from __future__ import annotations

import copy
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import pytest

from discovery_agent import memory_storage
from src.config.settings import settings


def _reset_client() -> None:
    memory_storage._client = None  # noqa: SLF001


def test_unconfigured_memory_reads_empty_and_refuses_to_claim_a_save(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "CORE_AUTOMATION_SUPABASE_URL", "")
    monkeypatch.setattr(settings, "CORE_AUTOMATION_SUPABASE_API_KEY", "")
    monkeypatch.setattr(memory_storage, "_client", None)
    assert memory_storage.get_credentials() == {}
    assert memory_storage.get_procedures() == {}
    with pytest.raises(RuntimeError, match="must be set"):
        memory_storage.set_credentials({"test_username": "example-user"})


def test_normalize_user_email_always_returns_shared_scope() -> None:
    """Per-user separation was removed: every input resolves to 'shared'."""
    assert memory_storage._normalize_user_email("User@Example.COM") == "shared"  # noqa: SLF001  # nosec
    assert memory_storage._normalize_user_email(None) == "shared"  # noqa: SLF001  # nosec
    assert memory_storage._normalize_user_email("   ") == "shared"  # noqa: SLF001  # nosec


def test_scope_lock_is_shared_across_users() -> None:
    lock_a = memory_storage._get_scope_lock("user@example.com")
    lock_b = memory_storage._get_scope_lock("user@example.com")
    lock_other = memory_storage._get_scope_lock("other@example.com")
    assert lock_a is lock_b  # nosec
    assert lock_a is lock_other  # nosec — single shared store, single lock


def test_mutate_credentials_preserves_concurrent_updates() -> None:
    backing_state: dict[str, object] = {
        settings.DISCOVERY_AGENT_CREDENTIALS_STATE_KEY: {}
    }

    def read_state(_user_email=None):
        return copy.deepcopy(backing_state)

    def write_state(state, _user_email=None):
        backing_state.clear()
        backing_state.update(copy.deepcopy(state))

    def add(key: str, value: str) -> None:
        def mutate(credentials: dict[str, str]) -> None:
            time.sleep(0.02)
            credentials[key] = value

        memory_storage.mutate_credentials(mutate)

    with (
        patch.object(memory_storage, "_read_state", side_effect=read_state),
        patch.object(memory_storage, "_write_state", side_effect=write_state),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        futures = [
            executor.submit(add, "client_email", "client@example.test"),
            executor.submit(add, "pa_email", "pa@example.test"),
        ]
        for future in futures:
            future.result()

    assert backing_state[settings.DISCOVERY_AGENT_CREDENTIALS_STATE_KEY] == {
        "client_email": "client@example.test",
        "pa_email": "pa@example.test",
    }


def test_write_state_upserts_storage_apps_and_scoped_row() -> None:
    _reset_client()
    client = MagicMock()
    apps_select = MagicMock()
    apps_select.eq.return_value = apps_select
    apps_select.execute.return_value = MagicMock(data=[])

    apps_insert = MagicMock()
    apps_insert.execute.return_value = MagicMock(
        data=[{"app_name": settings.DISCOVERY_AGENT_MEMORY_APP_NAME}]
    )

    states_select = MagicMock()
    states_select.eq.return_value = states_select
    states_select.execute.return_value = MagicMock(data=[])

    states_insert = MagicMock()
    states_insert.execute.return_value = MagicMock(
        data=[{"app_name": settings.DISCOVERY_AGENT_MEMORY_APP_NAME}]
    )

    apps_table = MagicMock()
    apps_table.select.return_value = apps_select
    apps_table.insert.return_value = apps_insert

    states_table = MagicMock()
    states_table.select.return_value = states_select
    states_table.insert.return_value = states_insert

    def table(name: str) -> MagicMock:
        if name == "storage_apps":
            return apps_table
        if name == "storage_app_states":
            return states_table
        raise AssertionError(f"unexpected table {name}")

    client.table.side_effect = table

    with patch.object(memory_storage, "_get_client", return_value=client):
        memory_storage._write_state(
            {"_credentials": {"api": "secret"}}, "User@Example.COM"
        )  # noqa: SLF001

    apps_table.insert.assert_called_once_with(
        {"app_name": settings.DISCOVERY_AGENT_MEMORY_APP_NAME}
    )
    states_table.insert.assert_called_once_with(
        {
            "app_name": settings.DISCOVERY_AGENT_MEMORY_APP_NAME,
            "user_email": "shared",
            "state": {
                settings.DISCOVERY_AGENT_CREDENTIALS_STATE_KEY: {"api": "secret"}
            },
        }
    )


def test_read_state_queries_app_name_and_user_email() -> None:
    _reset_client()
    client = MagicMock()
    select_builder = MagicMock()
    select_builder.eq.return_value = select_builder
    select_builder.execute.return_value = MagicMock(
        data=[{"state": {"_credentials": {"k": "v"}}}]
    )
    states_table = MagicMock()
    states_table.select.return_value = select_builder
    client.table.return_value = states_table

    with patch.object(memory_storage, "_get_client", return_value=client):
        state = memory_storage._read_state("user@example.com")  # noqa: SLF001

    assert state == {settings.DISCOVERY_AGENT_CREDENTIALS_STATE_KEY: {"k": "v"}}  # nosec
    eq_calls = [call.args[0] for call in select_builder.eq.call_args_list]
    assert eq_calls == ["app_name", "user_email"]  # nosec
    assert select_builder.eq.call_args_list[0].args == (  # nosec
        "app_name",
        settings.DISCOVERY_AGENT_MEMORY_APP_NAME,
    )
    assert select_builder.eq.call_args_list[1].args == (
        "user_email",
        "shared",
    )  # nosec
