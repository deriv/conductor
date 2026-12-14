"""Tests for api_agent tool registration and prompt loading."""

from __future__ import annotations

from pathlib import Path


def _agent_tool_names() -> set[str]:
    from api_agent.tools.tool_manager import get_agent_tools

    return {
        getattr(tool, "name", None) or getattr(tool, "__name__", None)
        for tool in get_agent_tools()
    }


def test_openapi_catalog_tool_is_registered() -> None:
    """Agent must expose the synced OpenAPI catalog lookup."""
    assert "fetch_home_core_openapi" in _agent_tool_names()


def test_m2m_auth_kb_tools_are_registered() -> None:
    """Agent must expose the M2M auth KB tools for scope/auth questions."""
    tool_names = _agent_tool_names()
    assert "m2m_auth_stats" in tool_names
    assert "m2m_auth_search" in tool_names
    assert "m2m_auth_get_file" in tool_names
    assert "m2m_auth_list_files" in tool_names
    assert "m2m_auth_find_references" in tool_names


def test_xano_kb_tools_are_registered() -> None:
    """Agent must expose the parameterized Xano files KB tools."""
    tool_names = _agent_tool_names()
    assert "xano_kb_search" in tool_names
    assert "xano_kb_list_files" in tool_names
    assert "xano_kb_get_file" in tool_names
    assert "xano_kb_find_callers" in tool_names
    assert "xano_kb_stats" in tool_names


def test_tool_surface_is_read_only_and_minimal() -> None:
    """Exactly the reference-lookup tool surface — nothing that writes."""
    assert _agent_tool_names() == {
        "get_current_date",
        "fetch_home_core_openapi",
        "m2m_auth_stats",
        "m2m_auth_search",
        "m2m_auth_get_file",
        "m2m_auth_list_files",
        "m2m_auth_find_references",
        "xano_kb_search",
        "xano_kb_list_files",
        "xano_kb_get_file",
        "xano_kb_find_callers",
        "xano_kb_stats",
    }


def test_prompt_loads_with_expected_identity() -> None:
    from api_agent.prompts.load_prompt import load_api_agent_prompt

    prompt = load_api_agent_prompt(
        Path(__file__).parent.parent.parent
        / "api_agent"
        / "prompts"
        / "agent_prompt.yaml"
    )
    assert prompt.agent_name == "api_agent"
    assert "M2M" in prompt.agent_instruction
    assert "fetch_home_core_openapi" in prompt.agent_instruction
    assert "xano_kb_search" in prompt.agent_instruction
    # Anti-misrouting boundaries must stay in the prompt.
    assert "System Analysis Engineer" in prompt.agent_instruction


def test_root_agent_builds_with_expected_name() -> None:
    from api_agent.agent import root_agent

    assert root_agent.name == "api_agent"
