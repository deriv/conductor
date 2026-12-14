"""Tests for spec_coder_agent tool manager include_* composition."""

import inspect
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock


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

_STUBBED = (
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
_orig = {name: sys.modules.get(name) for name in _STUBBED}
_STUB_BY_NAME = {
    "system_analysis_agent.tools.service_dependency_tools": _STUB_SERVICE_DEP_TOOLS,
}
for _name in _STUBBED:
    if _orig[_name] is None:
        sys.modules[_name] = _STUB_BY_NAME.get(_name, MagicMock())

from spec_coder_agent.tools import tool_manager as tm  # noqa: E402
from src.config.settings import settings  # noqa: E402
from src.utils.spec_ci_unattended import (  # noqa: E402
    SPEC_CODER_NON_UI_CI_TOOL_KWARGS,
)

for _name, _original in _orig.items():
    if _original is None:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _original


def _names(**kwargs) -> list[str]:
    return [
        getattr(t, "name", getattr(t, "__name__", ""))
        for t in tm.get_agent_tools(**kwargs)
    ]


def test_non_ui_ci_profile_omits_visual_tools() -> None:
    names = _names(**SPEC_CODER_NON_UI_CI_TOOL_KWARGS)

    assert "browser_tool" not in names
    assert "compare_screenshots" not in names
    assert "validate_visual_acceptance_contract" not in names
    assert "validate_visual_acceptance_evidence" not in names


def test_registers_core_tools_and_skills() -> None:
    tools = tm.get_agent_tools(
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    names = [getattr(t, "name", getattr(t, "__name__", "")) for t in tools]
    assert "openspec_create_change" not in names
    assert "list_design_system_components" in names
    assert "fetch_home_core_openapi" in names
    assert "xano_kb_search" in names
    assert "fetch_service_api_contract" in names
    assert "fetch_business_context" in names
    assert "discover_website_assets" in names
    assert "download_website_assets" in names
    assert "rewrite_asset_references" in names
    assert "compare_screenshots" in names
    assert "compare_computed_styles" in names
    assert "gh_pr_status" in names
    assert "gh_pr_view" in names
    assert "gh_pr_list" in names
    assert "gh_project_list" in names
    assert "comment_on_github_issue" in names
    assert "record_pr_link_on_issue" in names
    assert "reset_crawled_api_capture" not in names
    assert "get_crawled_api_endpoints" not in names
    skill = tools[0]
    loaded = set(skill._skills.keys())
    for name in settings.OPENSPEC_LIFECYCLE_SKILL_NAMES:
        assert name in loaded
    for name in settings.SPEC_CODER_ORG_SKILL_NAMES:
        assert name in loaded
    for name in settings.SPEC_CODER_SPEC_DIRECTORY_SKILL_NAMES:
        assert name in loaded
    assert "code-to-spec" not in loaded
    assert "convert-spec" not in loaded
    assert "website-builder" in loaded
    assert "website-cloning" in loaded
    assert "spec-based-coder" in loaded
    assert "home-your-website" not in loaded


def test_include_org_skills_false() -> None:
    tools = tm.get_agent_tools(
        include_org_skills=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    loaded = set(tools[0]._skills.keys())
    for name in settings.SPEC_CODER_ORG_SKILL_NAMES:
        assert name not in loaded
    for name in settings.SPEC_CODER_SPEC_DIRECTORY_SKILL_NAMES:
        assert name in loaded


def test_include_openspec_tools_false() -> None:
    names = _names(
        include_openspec_tools=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    assert "openspec_init_project" not in names


def test_include_design_system_and_openapi_isolation() -> None:
    names = _names(
        include_design_system_tools=False,
        include_home_openapi_tool=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    assert "list_design_system_components" not in names
    assert "fetch_design_system_guide" not in names
    assert "fetch_home_core_openapi" not in names
    assert "xano_kb_search" in names


def test_include_xano_kb_tools_false_omits_them() -> None:
    names = _names(
        include_xano_kb_tools=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    assert "xano_kb_search" not in names
    assert "xano_kb_list_files" not in names
    assert "xano_kb_get_file" not in names


def test_fetch_home_core_openapi_is_offloaded_off_the_event_loop() -> None:
    tools = tm.get_agent_tools(
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    openapi = next(
        tool
        for tool in tools
        if getattr(tool, "__name__", "") == "fetch_home_core_openapi"
    )
    assert inspect.iscoroutinefunction(openapi)


def test_include_service_api_contract_tool_false_omits_it() -> None:
    names = _names(
        include_service_api_contract_tool=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    assert "fetch_service_api_contract" not in names


def test_include_business_context_tool_false_omits_it() -> None:
    names = _names(
        include_business_context_tool=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    assert "fetch_business_context" not in names


def test_include_website_asset_tools_false_omits_them() -> None:
    names = _names(
        include_website_asset_tools=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    assert "discover_website_assets" not in names
    assert "download_website_assets" not in names
    assert "rewrite_asset_references" not in names


def test_include_visual_diff_tools_false_omits_them() -> None:
    names = _names(
        include_visual_diff_tools=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    assert "compare_screenshots" not in names
    assert "compare_computed_styles" not in names


def test_include_website_cloning_skill_false_omits_it() -> None:
    tools = tm.get_agent_tools(
        include_website_cloning_skill=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    loaded = set(tools[0]._skills.keys())
    assert "website-cloning" not in loaded
    assert "website-builder" in loaded


def test_dev_server_tools_included_by_default() -> None:
    names = _names(
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    assert "start_background_process" in names
    assert "background_process_status" in names
    assert "stop_background_process" in names


def test_include_dev_server_tools_false() -> None:
    names = _names(
        include_dev_server_tools=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    assert "start_background_process" not in names
    assert "background_process_status" not in names
    assert "stop_background_process" not in names


def test_include_github_project_tools_false_omits_them() -> None:
    names = _names(
        include_github_project_tools=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    for name in ("gh_pr_status", "gh_pr_view", "gh_pr_list", "gh_project_list"):
        assert name not in names


def test_include_slack_surface_false_omits_clickup() -> None:
    names = _names(
        include_slack_surface=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_browser_tool=False,
    )
    assert "fetch_clickup_task_description" not in names
    assert "get_current_date" in names


def test_browser_tool_uses_code_executor_sandbox_url(monkeypatch) -> None:
    captured: dict = {}

    def fake_create_browser_tool(**kwargs):
        captured.update(kwargs)
        return _named_tool_stub("browser_tool")

    monkeypatch.setattr(tm, "create_browser_tool", fake_create_browser_tool)

    names = _names(
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_dev_server_tools=False,
    )
    assert "browser_tool" in names
    assert captured["sandbox_bridge_url"] == settings.BROWSER_SERVER_URL
    assert captured["allow_host_control"] is False


def test_include_api_discovery_tools_false_omits_them() -> None:
    names = _names(
        include_api_discovery_tools=False,
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_dev_server_tools=False,
    )
    assert "reset_crawled_api_capture" not in names
    assert "get_crawled_api_endpoints" not in names


def test_api_discovery_tools_are_registered_with_browser() -> None:
    names = _names(
        include_posthog=False,
        include_figma=False,
        include_playwright_runners=False,
        include_dev_server_tools=False,
    )
    assert "reset_crawled_api_capture" in names
    assert "get_crawled_api_endpoints" in names


def test_spec_coder_settings_defaults() -> None:
    assert settings.SPEC_CODER_AGENT_MAX_CONTEXT_TOKENS == 1_000_000
    assert settings.SPEC_CODER_COVERAGE_THRESHOLD == 0.8
    assert settings.SPEC_CODER_INCLUDE_POSTHOG is True
    assert settings.SPEC_CODER_INCLUDE_FIGMA is True
    assert settings.SPEC_CODER_INCLUDE_OPENSPEC_COMMANDS_BLOCK is True
    # SPEC_CODER_DESIGN_SYSTEM_PACKAGES is empty by default; operators configure via env var
    assert "spec-based-coder" in settings.SPEC_CODER_AGENT_SKILL_NAMES
    assert "website-builder" in settings.SPEC_CODER_AGENT_SKILL_NAMES
    assert "website-cloning" in settings.SPEC_CODER_AGENT_SKILL_NAMES
    for missing in ("your-website", "design-system", "your-tone-of-voice"):
        assert missing not in settings.SPEC_CODER_AGENT_SKILL_NAMES


def test_prompt_agent_name_is_spec_coder() -> None:
    from pathlib import Path

    from spec_coder_agent.prompts.load_prompt import load_spec_coder_agent_prompt

    prompt = load_spec_coder_agent_prompt(
        Path("spec_coder_agent/prompts/agent_prompt.yaml")
    )
    assert prompt.agent_name == "spec_coder_agent"
    assert (
        "any stack" in prompt.agent_description.lower()
        or "OpenSpec" in prompt.agent_description
    )
    assert "A crawl is evidence of observed traffic, not" in prompt.agent_instruction
    assert "response-body schemas and error semantics" in prompt.agent_instruction
    assert "sanctioned contract source" in prompt.agent_instruction
    assert (
        "fetch_service_api_contract(service_name, contract_path, ref)"
        in prompt.agent_instruction
    )
    assert "record_pr_link_on_issue" in prompt.agent_instruction
    assert "existing feature PR URL as both" in prompt.agent_instruction
    assert "the feature PR is marked ready" in prompt.agent_instruction
    assert (
        "Never create a second implementation branch or PR" in prompt.agent_instruction
    )
    assert "do not fail the run" in prompt.agent_instruction
    assert "/opsx:verify" in prompt.agent_instruction
    assert ".buildwright/commands/bw-verify.md" in prompt.agent_instruction
    assert "code and security review" in prompt.agent_instruction
    assert "spec-standard" in prompt.agent_instruction
    assert "Requirements: <heading>" in prompt.agent_instruction


def test_spec_based_coder_skill_records_implementation_on_issue() -> None:
    from pathlib import Path

    text = Path("src/agents/skills/spec-based-coder/SKILL.md").read_text()
    assert "record_pr_link_on_issue" in text
    assert "If no originating issue" in text
    assert "can be resolved" in text
    assert "ready for review" in text
    assert "/opsx:verify" in text
    assert ".buildwright/commands/bw-verify.md" in text
    assert "code and security review" in text
    assert "existing feature PR URL as both" in text
