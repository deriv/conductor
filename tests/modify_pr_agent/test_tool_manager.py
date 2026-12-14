"""Tests for modify_pr_agent tool composition and CI registration."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from src.utils.spec_ci_unattended import (
    CI_LEAN_AGENT_BUILDERS,
    MODIFY_PR_CI_SKIP_PROMPT,
    MODIFY_PR_CI_TOOL_KWARGS,
    merge_modify_pr_tool_kwargs,
    overlay_unattended_spec_agents,
)


def test_modify_pr_ci_kwargs_match_spec_coder_lean_drops() -> None:
    assert merge_modify_pr_tool_kwargs(False) == {}
    assert merge_modify_pr_tool_kwargs(True) == MODIFY_PR_CI_TOOL_KWARGS
    for key in (
        "include_posthog",
        "include_github_project_tools",
        "include_slack_surface",
    ):
        assert MODIFY_PR_CI_TOOL_KWARGS[key] is False


def test_ci_lean_builders_include_modify_pr_agent() -> None:
    assert ("modify_pr_agent", "modify_pr_agent.agent", "build_agent") in (
        CI_LEAN_AGENT_BUILDERS
    )


def test_overlay_builds_modify_pr_agent() -> None:
    ci_modify = object()
    modules = {
        "discovery_agent.agent": MagicMock(
            build_ci_explore_agent=MagicMock(return_value=object()),
            build_ci_verify_agent=MagicMock(return_value=object()),
        ),
        "spec_agent.agent": MagicMock(build_agent=MagicMock(return_value=object())),
        "spec_coder_agent.agent": MagicMock(
            build_agent=MagicMock(return_value=object())
        ),
        "modify_pr_agent.agent": MagicMock(
            build_agent=MagicMock(return_value=ci_modify)
        ),
        "issue_to_pr_agent.agent": MagicMock(
            build_agent=MagicMock(return_value=object())
        ),
        "code_reviewer.agent": MagicMock(build_agent=MagicMock(return_value=object())),
        "security_reviewer.agent": MagicMock(
            build_agent=MagicMock(return_value=object())
        ),
    }
    with patch(
        "src.utils.spec_ci_unattended.importlib.import_module",
        side_effect=lambda name: modules[name],
    ):
        out = overlay_unattended_spec_agents({"discovery_agent": object()})
        # Builds are lazy: nothing is imported or built until first access.
        modules["modify_pr_agent.agent"].build_agent.assert_not_called()
        assert out["modify_pr_agent"] is ci_modify
    modules["modify_pr_agent.agent"].build_agent.assert_called_once_with(
        unattended_ci=True
    )


def test_modify_pr_prompt_covers_full_openspec_journey() -> None:
    text = Path("modify_pr_agent/prompts/agent_prompt.yaml").read_text()
    assert "Propose" in text
    assert "openspec_create_change" in text
    assert "Apply" in text
    assert "Sync" in text
    assert "Archive" in text
    assert "existing" in text.lower()
    assert "second PR" in text or "second pull request" in text.lower()
    assert "simple path" in text.lower() or "Simple path" in text


def test_modify_pr_skip_prompt_pins_existing_branch() -> None:
    assert "existing PR" in MODIFY_PR_CI_SKIP_PROMPT
    assert "second PR" in MODIFY_PR_CI_SKIP_PROMPT


def test_modify_pr_tools_include_create_change_and_repo_skills() -> None:
    from modify_pr_agent.tools import tool_manager as tm

    fake_base = [MagicMock(name="base_tool")]
    fake_repo = SimpleNamespace(
        list_repository_skills=SimpleNamespace(__name__="list_repository_skills"),
        load_repository_skill=SimpleNamespace(__name__="load_repository_skill"),
        load_repository_skill_resource=SimpleNamespace(
            __name__="load_repository_skill_resource"
        ),
    )
    with (
        patch(
            "modify_pr_agent.tools.tool_manager.get_spec_coder_tools",
            return_value=fake_base,
        ) as get_coder,
        patch(
            "modify_pr_agent.tools.tool_manager._load_read_repo_skills",
            return_value=fake_repo,
        ),
        patch(
            "modify_pr_agent.tools.tool_manager.combine_tool_bundles",
            side_effect=lambda *bundles: [
                item for bundle in bundles for item in bundle
            ],
        ),
        patch(
            "modify_pr_agent.tools.tool_manager.offload_sync_tool",
            side_effect=lambda tool: tool,
        ),
    ):
        tools = tm.get_agent_tools(include_posthog=False)
    get_coder.assert_called_once_with(
        include_posthog=False,
        additional_skill_sources=[(tm._ISSUE_TO_PR_SKILLS_DIR, ["buildwright"])],
    )
    names = [
        getattr(tool, "__name__", None)
        or getattr(tool, "name", None)
        or type(tool).__name__
        for tool in tools
    ]
    assert "openspec_create_change" in names
    assert "list_repository_skills" in names
    assert "load_repository_skill" in names
    assert "load_repository_skill_resource" in names


@pytest.mark.asyncio
async def test_modify_pr_exposes_one_skill_toolset_with_unique_function_names() -> None:
    """Providers reject the duplicate list/load tools from separate skill sets."""
    from google.adk.tools.skill_toolset import SkillToolset

    from modify_pr_agent.tools.tool_manager import get_agent_tools

    tools = get_agent_tools(include_posthog=False, include_figma=False)
    skillsets = [tool for tool in tools if isinstance(tool, SkillToolset)]
    assert len(skillsets) == 1
    names = [tool.name for tool in await skillsets[0].get_tools()]
    assert len(names) == len(set(names))
