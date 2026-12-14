"""Tests for the OpenSpec Planner (spec_agent) tool manager.

Strategy
--------
``spec_agent.tools.tool_manager`` imports four functions directly from
``system_analysis_agent.tools.service_dependency_tools`` at module level.
Importing that sub-module causes Python to first execute
``system_analysis_agent/__init__.py``, which loads the full agent tree and
requires Supabase credentials. Stub those modules for the import instant only.
"""

import inspect
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def _named_tool_stub(tool_name: str) -> MagicMock:
    mock = MagicMock()
    mock.name = tool_name
    return mock


_STUB_SERVICE_DEP_TOOLS = SimpleNamespace(
    service_dependency_find=_named_tool_stub("service_dependency_find"),
    service_dependency_get_dependencies=_named_tool_stub(
        "service_dependency_get_dependencies"
    ),
    service_dependency_get_dependents=_named_tool_stub(
        "service_dependency_get_dependents"
    ),
    service_dependency_stats=_named_tool_stub("service_dependency_stats"),
)

_STUBBED_MODULE_NAMES = (
    "system_analysis_agent",
    "system_analysis_agent.agent",
    "system_analysis_agent.agents",
    "system_analysis_agent.agents.agent_factory",
    "system_analysis_agent.config",
    "system_analysis_agent.config.settings",
    "system_analysis_agent.storage",
    "system_analysis_agent.tools",
    "system_analysis_agent.tools.service_dependency_tools",
)
_stub_originals = {name: sys.modules.get(name) for name in _STUBBED_MODULE_NAMES}
_STUB_BY_NAME = {
    "system_analysis_agent.tools.service_dependency_tools": _STUB_SERVICE_DEP_TOOLS,
}
for _name in _STUBBED_MODULE_NAMES:
    if _stub_originals[_name] is None:
        sys.modules[_name] = _STUB_BY_NAME.get(_name, MagicMock())

from spec_agent.tools import tool_manager as target_module  # noqa: E402
from src.config.settings import settings  # noqa: E402

for _name, _original in _stub_originals.items():
    if _original is None:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _original


def _tool_names(**kwargs) -> list[str]:
    return [
        getattr(tool, "name", getattr(tool, "__name__", ""))
        for tool in target_module.get_agent_tools(**kwargs)
    ]


def test_get_agent_tools_loads_skills_from_src_agents_skills() -> None:
    """Planner skills load from src/agents/skills, never .pi/skills."""
    tools = target_module.get_agent_tools()
    assert target_module._SHARED_SKILLS_DIR.name == "skills"
    assert target_module._SHARED_SKILLS_DIR.parent.name == "agents"
    assert ".pi" not in target_module._SHARED_SKILLS_DIR.parts

    skill_toolset = tools[0]
    loaded = set(skill_toolset._skills.keys())
    for name in settings.OPENSPEC_LIFECYCLE_SKILL_NAMES:
        assert name in loaded
    assert settings.OPENSPEC_COMMANDS_SKILL_NAME in loaded
    assert "openspec-store-guide" not in loaded
    for name in settings.SPEC_AGENT_ORG_SKILL_NAMES:
        assert name in loaded
    for name in settings.SPEC_DIRECTORY_SKILL_NAMES:
        assert name in loaded
    assert "service-dependency-guide" in loaded


def test_get_agent_tools_multi_repo_skills_default_off() -> None:
    """Multi-repo delivery skills stay off unless include flag is True."""
    tools = target_module.get_agent_tools()
    loaded = set(tools[0]._skills.keys())
    for name in target_module._MULTI_REPO_SKILL_NAMES:
        assert name not in loaded

    tools_on = target_module.get_agent_tools(include_multi_repo_skills=True)
    loaded_on = set(tools_on[0]._skills.keys())
    for name in target_module._MULTI_REPO_SKILL_NAMES:
        assert name in loaded_on


def test_include_org_skills_false_omits_org_skills() -> None:
    tools = target_module.get_agent_tools(include_org_skills=False)
    loaded = set(tools[0]._skills.keys())
    for name in settings.SPEC_AGENT_ORG_SKILL_NAMES:
        assert name not in loaded
    for name in settings.SPEC_DIRECTORY_SKILL_NAMES:
        assert name in loaded


def test_get_agent_tools_grilling_skill_on_by_default() -> None:
    """spec-grilling loads by default (settings.SPEC_AGENT_INCLUDE_GRILLING_SKILL)."""
    tools = target_module.get_agent_tools()
    loaded = set(tools[0]._skills.keys())
    for name in target_module._GRILLING_SKILL_NAMES:
        assert name in loaded


def test_get_agent_tools_grilling_skill_off_when_disabled() -> None:
    """include_grilling_skill=False hard-excludes spec-grilling from the toolset."""
    tools = target_module.get_agent_tools(include_grilling_skill=False)
    loaded = set(tools[0]._skills.keys())
    for name in target_module._GRILLING_SKILL_NAMES:
        assert name not in loaded


def test_get_agent_tools_grilling_skill_excluded_under_ci_mode(monkeypatch) -> None:
    """The default (include_grilling_skill=None) must exclude spec-grilling under
    is_ci_mode(), regardless of settings.SPEC_AGENT_INCLUDE_GRILLING_SKILL and
    regardless of whether spec_agent.agent was already imported elsewhere in the
    process — the check happens here, at toolset-build time, not via a fragile
    settings mutation the CI runner has to race against an import order."""
    monkeypatch.setattr(target_module, "is_ci_mode", lambda: True)
    tools = target_module.get_agent_tools()
    loaded = set(tools[0]._skills.keys())
    for name in target_module._GRILLING_SKILL_NAMES:
        assert name not in loaded


def test_get_agent_tools_grilling_skill_explicit_true_overrides_ci_mode(
    monkeypatch,
) -> None:
    """An explicit include_grilling_skill=True bypasses the CI default entirely
    (only the None-default path bakes in is_ci_mode())."""
    monkeypatch.setattr(target_module, "is_ci_mode", lambda: True)
    tools = target_module.get_agent_tools(include_grilling_skill=True)
    loaded = set(tools[0]._skills.keys())
    for name in target_module._GRILLING_SKILL_NAMES:
        assert name in loaded


def test_get_agent_tools_registers_openspec_lifecycle_tools() -> None:
    tool_names = _tool_names()
    for name in (
        "openspec_init_project",
        "openspec_list_changes",
        "openspec_create_change",
        "openspec_get_status",
        "openspec_get_instructions",
        "openspec_get_apply_instructions",
        "openspec_validate_item",
        "fetch_design_system_guide",
        "fetch_home_core_openapi",
        "xano_kb_search",
        "fetch_business_context",
        "discover_website_assets",
        "download_website_assets",
        "rewrite_asset_references",
        "compare_screenshots",
        "compare_computed_styles",
        "create_github_issue",
        "record_pr_link_on_issue",
        "search_repositories",
        "gh_pr_status",
        "gh_pr_view",
        "gh_pr_list",
        "gh_project_list",
        "read_text_file",
        "write_file",
        "browser_tool",
        "reset_crawled_api_capture",
        "get_crawled_api_endpoints",
    ):
        assert name in tool_names


def test_include_browser_tool_false_omits_browser() -> None:
    tool_names = _tool_names(include_browser_tool=False)
    assert "browser_tool" not in tool_names
    assert "reset_crawled_api_capture" not in tool_names
    assert "get_crawled_api_endpoints" not in tool_names


def test_include_api_discovery_tools_false_omits_them() -> None:
    tool_names = _tool_names(include_api_discovery_tools=False)
    assert "reset_crawled_api_capture" not in tool_names
    assert "get_crawled_api_endpoints" not in tool_names


def test_include_business_context_tool_false_omits_it() -> None:
    tool_names = _tool_names(include_business_context_tool=False)
    assert "fetch_business_context" not in tool_names


def test_include_home_openapi_tool_false_omits_it() -> None:
    tool_names = _tool_names(include_home_openapi_tool=False)
    assert "fetch_home_core_openapi" not in tool_names
    assert "xano_kb_search" in tool_names


def test_include_xano_kb_tools_false_omits_them() -> None:
    tool_names = _tool_names(include_xano_kb_tools=False)
    assert "xano_kb_search" not in tool_names
    assert "xano_kb_list_files" not in tool_names
    assert "xano_kb_get_file" not in tool_names


def test_include_design_system_tool_false_keeps_openapi() -> None:
    tool_names = _tool_names(include_design_system_tool=False)
    assert "fetch_design_system_guide" not in tool_names
    assert "fetch_home_core_openapi" in tool_names


def test_fetch_home_core_openapi_is_offloaded_off_the_event_loop() -> None:
    tools = target_module.get_agent_tools(include_design_system_tool=False)
    openapi = next(
        tool
        for tool in tools
        if getattr(tool, "__name__", "") == "fetch_home_core_openapi"
    )
    assert inspect.iscoroutinefunction(openapi)


def test_include_github_project_tools_false_omits_them() -> None:
    tool_names = _tool_names(include_github_project_tools=False)
    for name in ("gh_pr_status", "gh_pr_view", "gh_pr_list", "gh_project_list"):
        assert name not in tool_names


def test_include_slack_surface_false_omits_clickup() -> None:
    tool_names = _tool_names(include_slack_surface=False)
    assert "fetch_clickup_task_description" not in tool_names
    assert "get_current_date" in tool_names


def test_include_website_asset_tools_false_omits_them() -> None:
    tool_names = _tool_names(include_website_asset_tools=False)
    assert "discover_website_assets" not in tool_names
    assert "download_website_assets" not in tool_names
    assert "rewrite_asset_references" not in tool_names


def test_include_visual_diff_tools_false_omits_them() -> None:
    tool_names = _tool_names(include_visual_diff_tools=False)
    assert "compare_screenshots" not in tool_names
    assert "compare_computed_styles" not in tool_names
    assert "export_figma_baseline" not in tool_names
    assert "validate_visual_acceptance_contract" not in tool_names


def test_visual_acceptance_tools_are_included_with_visual_diff_tools() -> None:
    tool_names = _tool_names(include_visual_diff_tools=True)
    assert "export_figma_baseline" in tool_names
    assert "validate_visual_acceptance_contract" in tool_names


def test_include_posthog_registers_both_readonly_toolsets(monkeypatch) -> None:
    v1_toolset = _named_tool_stub("posthog_v1")
    v2_toolset = _named_tool_stub("posthog_v2")
    build_toolset = MagicMock(side_effect=[v1_toolset, v2_toolset])
    monkeypatch.setitem(
        sys.modules,
        "src.tools.posthog_mcp",
        SimpleNamespace(build_posthog_mcp_toolset=build_toolset),
    )

    tool_names = _tool_names(include_posthog=True, include_figma=False)

    assert "posthog_v1" in tool_names
    assert "posthog_v2" in tool_names
    assert build_toolset.call_args_list[0].kwargs == {
        "tool_filter": target_module._parse_tools_csv(settings.POSTHOG_MCP_V1_TOOLS),
        "version": 1,
    }
    assert build_toolset.call_args_list[1].kwargs == {
        "tool_filter": target_module._parse_tools_csv(settings.POSTHOG_MCP_V2_TOOLS),
        "version": 2,
    }


def test_include_posthog_false_omits_posthog(monkeypatch) -> None:
    build_toolset = MagicMock()
    monkeypatch.setitem(
        sys.modules,
        "src.tools.posthog_mcp",
        SimpleNamespace(build_posthog_mcp_toolset=build_toolset),
    )

    tool_names = _tool_names(include_posthog=False, include_figma=False)

    assert not any(name.startswith("posthog_") for name in tool_names)
    build_toolset.assert_not_called()


def test_include_openspec_tools_false_omits_lifecycle() -> None:
    tool_names = _tool_names(include_openspec_tools=False)
    assert "openspec_init_project" not in tool_names


def test_settings_defaults_for_org_skills() -> None:
    assert settings.SPEC_AGENT_INCLUDE_MULTI_REPO_SKILLS is False
    assert settings.SPEC_AGENT_INCLUDE_GRILLING_SKILL is True
    assert settings.SPEC_AGENT_INCLUDE_OPENSPEC_COMMANDS_BLOCK is True
    assert settings.SPEC_AGENT_INCLUDE_POSTHOG is True
    assert settings.ORG_SKILLS_REF  # defaults to "main"
    # ORG_SKILLS_GIT_URL is empty by default; operators configure it via env var
    assert "prd-development" in settings.SPEC_AGENT_ORG_SKILL_NAMES
    assert "code-to-spec" in settings.SPEC_DIRECTORY_SKILL_NAMES
    assert "convert-spec" in settings.SPEC_DIRECTORY_SKILL_NAMES
    assert "spec-standard" in settings.SPEC_DIRECTORY_SKILL_NAMES
    # SPEC_DIRECTORY_REPO is empty by default; operators configure it via env var
    assert not hasattr(settings, "SPEC_AGENT_USE_OPENSPEC_STORE")
    assert not hasattr(settings, "OPENSPEC_STORE_ID")


@pytest.mark.parametrize(
    "flag",
    [
        "include_openspec_skills",
        "include_openspec_commands_skill",
    ],
)
def test_skill_include_flags_isolate(flag: str) -> None:
    kwargs = {flag: False}
    tools = target_module.get_agent_tools(**kwargs)
    loaded = set(tools[0]._skills.keys())
    if flag == "include_openspec_skills":
        for name in settings.OPENSPEC_LIFECYCLE_SKILL_NAMES:
            assert name not in loaded
    else:
        assert settings.OPENSPEC_COMMANDS_SKILL_NAME not in loaded
