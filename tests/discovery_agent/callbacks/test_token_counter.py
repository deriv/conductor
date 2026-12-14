"""Tests for discovery_agent token counting."""

from __future__ import annotations

from unittest.mock import MagicMock

from pydantic import BaseModel

from discovery_agent.callbacks.token_counter import _count_tokens


class _FakeLoadMemoryResponse(BaseModel):
    """Stand-in for ADK LoadMemoryResponse (Pydantic model in production)."""

    memories: list[dict[str, str]] = [{"content": "User prefers dark mode."}]


def test_count_tokens_dict_with_pydantic_values() -> None:
    """Dicts nested in function responses may contain non-JSON-serializable models."""
    payload = {"result": _FakeLoadMemoryResponse()}
    assert _count_tokens(payload) > 0


def test_count_tokens_pydantic_model_directly() -> None:
    assert _count_tokens(_FakeLoadMemoryResponse()) > 0


def test_count_tokens_function_response_part() -> None:
    part = MagicMock()
    part.text = None
    part.function_call = None
    part.function_response = MagicMock(
        name="load_memory",
        response={"result": _FakeLoadMemoryResponse()},
    )
    assert _count_tokens(part) > 0
