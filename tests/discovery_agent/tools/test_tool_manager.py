"""Unit tests for discovery_agent tool registration."""

import inspect
from unittest.mock import patch

from google.adk.tools.skill_toolset import SkillToolset

from src.config.settings import settings


def test_stored_password_lookup_normalizes_approved_key(monkeypatch) -> None:
    from discovery_agent.tools import tool_manager

    monkeypatch.setattr(
        tool_manager,
        "_get_credentials_direct",
        lambda: {"test_client_password": "stored-password-value"},
    )

    value = tool_manager._resolve_stored_password("  test_client_password  ")

    assert value == "stored-password-value"


def _get_agent_tools(*, profile: str = "full") -> list:
    """Call get_agent_tools(), skipping the npx-backed TestMu MCP
    toolset (network/subprocess heavy — irrelevant here)."""
    with patch(
        "discovery_agent.tools.tool_manager.build_testmu_mcp_toolset",
        return_value=None,
    ):
        from discovery_agent.tools.tool_manager import get_agent_tools

        return get_agent_tools(profile=profile)


def _tool_names() -> set[str]:
    """Return the set of registered tool names."""
    return {
        getattr(tool, "name", None) or getattr(tool, "__name__", None)
        for tool in _get_agent_tools()
    }


def test_issue_bundle_tools_are_registered() -> None:
    """The GitHub issue bundle's tools must be reachable by the agent."""
    names = _tool_names()

    assert "close_github_issue" in names
    assert "comment_on_github_issue" in names
    assert "list_github_labels" in names
    assert "create_github_label" in names
    assert "list_github_issues" in names
    assert "fetch_github_issue" in names
    assert "create_github_issue" in names
    assert "assign_github_issue" in names
    assert "record_builder_pipeline_stage" in names


def test_mobile_tool_is_deferred_behind_capabilities() -> None:
    """TestMu/mobile schemas stay off the first Slack QA turn."""
    from discovery_agent.tools.capabilities import DiscoveryCapabilities

    tools = _get_agent_tools()
    names = {
        getattr(tool, "name", None) or getattr(tool, "__name__", None) for tool in tools
    }
    assert "mobile_tool" not in names
    assert "hub_screenshot" not in names
    assert any(isinstance(tool, DiscoveryCapabilities) for tool in tools)


def test_fetch_business_context_is_registered() -> None:
    """The business-context fetch tool must be reachable by the agent."""
    names = _tool_names()

    assert "fetch_business_context" in names


def test_capability_search_fallback_is_registered() -> None:
    """Discovery bypasses the factory, so the handback search tool is explicit."""
    names = _tool_names()
    assert "search_agent_capabilities" in names


def test_run_command_is_registered_as_async() -> None:
    """Long executor waits must not block conductor-server's event loop."""
    run_commands = [
        tool
        for tool in _get_agent_tools()
        if (getattr(tool, "name", None) or getattr(tool, "__name__", None))
        == "run_command"
    ]

    assert len(run_commands) == 1  # nosec B101
    assert inspect.iscoroutinefunction(run_commands[0])  # nosec B101


def test_org_skills_loaded_into_combined_toolset() -> None:
    """The org-pinned discovery skills must load alongside local skills.

    Uses the same combined SkillToolset + register_skill_toolset wiring as
    spec_agent / spec_coder_agent / issue_to_pr_agent, so the background
    org-skills syncer can hot-reload them.
    """
    from discovery_agent.tools.tool_manager import _SKILL_NAMES

    tools = _get_agent_tools()
    skill_toolsets = [tool for tool in tools if isinstance(tool, SkillToolset)]
    assert len(skill_toolsets) == 1, (
        f"Expected exactly one SkillToolset, got {len(skill_toolsets)}"
    )
    skill_toolset = skill_toolsets[0]
    # _skills is a private ADK dict; _replace_toolset_skills (org_skills_sync.py)
    # guards against ADK renames the same way — fail with a clear message
    # instead of a bare AttributeError if google-adk ever renames/removes it.
    raw_skills = getattr(skill_toolset, "_skills", None)
    assert isinstance(raw_skills, dict), (
        "SkillToolset._skills renamed or removed — update this test + "
        "org_skills_sync._replace_toolset_skills"
    )
    loaded = set(raw_skills.keys())

    assert "feature-verification" in settings.DISCOVERY_AGENT_ORG_SKILL_NAMES
    assert "daily-bughunt" in settings.DISCOVERY_AGENT_ORG_SKILL_NAMES
    assert "usability-review" in settings.DISCOVERY_AGENT_ORG_SKILL_NAMES
    assert "web-quality-verify" in _SKILL_NAMES
    assert "quality-validator" in _SKILL_NAMES
    assert "quality-checks" not in _SKILL_NAMES
    assert "quality-automation" not in _SKILL_NAMES
    assert not any(name.startswith("quality-automation/qa-") for name in _SKILL_NAMES)
    for name in (
        "mobile-usability-audit",
        "ui-standards-audit",
        "ui-visual-hierarchy",
        "ui-layout-spacing",
        "ui-typography",
        "ui-color-contrast",
        "ui-components-states",
        "ui-consistency-sweep",
        "ui-depth-separation",
        "ui-imagery-icons",
    ):
        assert name in _SKILL_NAMES
    for name in settings.DISCOVERY_AGENT_ORG_SKILL_NAMES:
        assert name in loaded
    # Nested skill dirs (e.g. mobile-app/...) register under the leaf /
    # frontmatter name, not the relative path used in _SKILL_NAMES.
    for name in _SKILL_NAMES:
        assert name.rsplit("/", 1)[-1] in loaded


def test_verify_skill_records_builder_pipeline() -> None:
    from pathlib import Path

    text = Path("discovery_agent/skills/web-quality-verify/SKILL.md").read_text()
    assert "record_builder_pipeline_stage" in text


def test_ci_profiles_drop_unrelated_metered_tools() -> None:
    explore_names = {
        getattr(tool, "name", None) or getattr(tool, "__name__", None)
        for tool in _get_agent_tools(profile="ci_explore")
    }
    verify_names = {
        getattr(tool, "name", None) or getattr(tool, "__name__", None)
        for tool in _get_agent_tools(profile="ci_verify")
    }

    assert "browser_tool" in explore_names
    assert "performance_tool" in explore_names
    assert "mobile_tool" not in explore_names
    assert "testmu_check_configuration" not in explore_names

    assert "browser_tool" in verify_names
    assert "run_playwright_script" in verify_names
    assert "performance_tool" in verify_names
    assert "mobile_tool" not in verify_names
    assert "testmu_check_configuration" not in verify_names


def test_ci_profiles_retain_required_skill_dependencies():
    for profile in ("ci_explore", "ci_verify"):
        tools = _get_agent_tools(profile=profile)
        names = {
            getattr(tool, "name", None) or getattr(tool, "__name__", None)
            for tool in tools
        }
        assert {
            "clone_repository",
            "read_text_file",
            "run_command",
            "run_playwright_script",
            "upload_screenshot_to_github",
            "performance_tool",
        } <= names
        skills = next(t for t in tools if isinstance(t, SkillToolset))._skills
        expected = {
            "web-discovery",
            "playwright-core",
            "playwright-generator",
            "quality-automation-knowledge",
            "ui-standards-audit",
            "mobile-usability-audit",
        }
        if profile == "ci_explore":
            expected.add("quality-validator")
        assert expected <= set(skills)
        if profile == "ci_verify":
            assert "quality-validator" not in skills


def test_spawn_quality_checks_is_on_explore_profiles_only() -> None:
    from discovery_agent.tools.capabilities import DiscoveryCapabilities
    from discovery_agent.tools.spawn_quality_checks import (
        COLLECT_TOOL_NAME,
        SPAWN_TOOL_NAME,
    )

    def names(profile: str) -> set[str]:
        found: set[str] = set()
        for tool in _get_agent_tools(profile=profile):
            found.add(getattr(tool, "name", None) or getattr(tool, "__name__", None))
            if isinstance(tool, DiscoveryCapabilities):
                for inner in tool._tools:
                    found.add(
                        getattr(inner, "name", None) or getattr(inner, "__name__", None)
                    )
        return found

    assert SPAWN_TOOL_NAME in names("full")
    assert COLLECT_TOOL_NAME in names("full")
    assert SPAWN_TOOL_NAME in names("ci_explore")
    assert COLLECT_TOOL_NAME in names("ci_explore")
    assert SPAWN_TOOL_NAME not in names("ci_verify")
    assert COLLECT_TOOL_NAME not in names("ci_verify")
    assert "trigger_github_workflow" in names("full")
    assert "trigger_github_workflow" not in names("ci_explore")
    assert "trigger_github_workflow" in names("ci_verify")
