"""Tests for llm_usage_events writer and tracked LiteLLM wrappers."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.cost.ledger import (
    make_external_id,
    record_llm_usage_event,
    record_llm_usage_event_async,
    tokens_from_openai_usage,
)
from src.llm.tracked_completion import tracked_completion


def test_tokens_from_openai_usage_splits_cache() -> None:
    usage = SimpleNamespace(
        prompt_tokens=100,
        completion_tokens=10,
        cache_read_input_tokens=40,
        cache_creation_input_tokens=10,
    )
    tokens = tokens_from_openai_usage(usage)
    assert tokens["input_tokens"] == 50
    assert tokens["cached_input_tokens"] == 40
    assert tokens["cache_write_tokens"] == 10
    assert tokens["output_tokens"] == 10


def test_make_external_id_hashes_when_too_long() -> None:
    long = "x" * 300
    eid = make_external_id("origin", long)
    assert eid.startswith("h:")
    assert len(eid) <= 200


def test_record_llm_usage_event_upserts_idempotent_key() -> None:
    client = MagicMock()
    client.table.return_value.upsert.return_value.execute.return_value = MagicMock()
    with (
        patch("src.cost.ledger.settings") as settings,
        patch("src.cost.ledger._get_client", return_value=client),
    ):
        settings.LLM_COST_TRACKING_ENABLED = True
        ok = record_llm_usage_event(
            origin="test",
            external_id="call-1",
            model="claude-sonnet-5",
            input_tokens=10,
            cached_input_tokens=2,
            cache_write_tokens=1,
            output_tokens=3,
            cost_usd=0.01,
            person="Unattributed",
            entrypoint="unit",
            repository="https://github.com/Org/Repo.git",
        )
    assert ok is True
    client.table.assert_called_with("llm_usage_events")
    kwargs = client.table.return_value.upsert.call_args
    row = kwargs.args[0]
    assert row["origin"] == "test"
    assert row["external_id"] == "call-1"
    assert row["repository"] == "org/repo"
    assert "prompt" not in row
    assert "messages" not in row
    assert kwargs.kwargs["on_conflict"] == "origin,external_id"


def test_record_llm_usage_event_drops_invalid_repository() -> None:
    client = MagicMock()
    client.table.return_value.upsert.return_value.execute.return_value = MagicMock()
    with (
        patch("src.cost.ledger.settings") as settings,
        patch("src.cost.ledger._get_client", return_value=client),
    ):
        settings.LLM_COST_TRACKING_ENABLED = True
        record_llm_usage_event(
            origin="test",
            external_id="call-2",
            model="claude-sonnet-5",
            input_tokens=1,
            output_tokens=1,
            repository="not-a-repo",
        )
    row = client.table.return_value.upsert.call_args.args[0]
    assert row["repository"] is None


def test_record_llm_usage_event_fails_open() -> None:
    client = MagicMock()
    client.table.return_value.upsert.return_value.execute.side_effect = RuntimeError(
        "db down"
    )
    with (
        patch("src.cost.ledger.settings") as settings,
        patch("src.cost.ledger._get_client", return_value=client),
    ):
        settings.LLM_COST_TRACKING_ENABLED = True
        ok = record_llm_usage_event(
            origin="test",
            external_id="call-2",
            model="m",
            input_tokens=1,
            output_tokens=1,
        )
    assert ok is False


def test_record_llm_usage_event_async_awaits_upsert() -> None:
    """Async wrapper must finish the upsert before returning (not fire-and-forget)."""
    client = MagicMock()
    client.table.return_value.upsert.return_value.execute.return_value = MagicMock()
    with (
        patch("src.cost.ledger.settings") as settings,
        patch("src.cost.ledger._get_client", return_value=client),
    ):
        settings.LLM_COST_TRACKING_ENABLED = True
        ok = asyncio.run(
            record_llm_usage_event_async(
                origin="test",
                external_id="call-async-1",
                model="claude-sonnet-5",
                input_tokens=10,
                output_tokens=3,
            )
        )
    assert ok is True
    client.table.return_value.upsert.assert_called_once()
    row = client.table.return_value.upsert.call_args.args[0]
    assert row["external_id"] == "call-async-1"


def test_tracked_completion_records_one_ledger_event() -> None:
    response = SimpleNamespace(
        id="resp-1",
        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=2),
        choices=[SimpleNamespace(message=SimpleNamespace(content="hi"))],
    )
    with (
        patch("src.llm.tracked_completion.litellm.completion", return_value=response),
        patch("src.llm.tracked_completion.record_llm_usage_event") as record,
    ):
        out = tracked_completion(
            origin="rag",
            model="openai/claude-haiku-4-5",
            messages=[{"role": "user", "content": "secret prompt"}],
        )
    assert out is response
    record.assert_called_once()
    kwargs = record.call_args.kwargs
    assert kwargs["origin"] == "rag"
    assert kwargs["external_id"] == "resp-1"
    assert kwargs["input_tokens"] == 5
    assert kwargs["output_tokens"] == 2
    # No prompt/content leaked into ledger kwargs.
    assert "messages" not in kwargs
    assert "content" not in kwargs
