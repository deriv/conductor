"""Tests for issue-to-PR BuildWright skill wiring."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from google.adk.skills import load_skill_from_dir

_SKILL_DIR = (
    Path(__file__).resolve().parents[3] / "issue_to_pr_agent" / "skills" / "buildwright"
)


def test_buildwright_skill_loads() -> None:
    skill = load_skill_from_dir(_SKILL_DIR)
    instructions = skill.instructions

    assert skill.name == "buildwright"  # nosec
    assert "buildwright" in skill.description.lower()  # nosec
    assert ".buildwright" in instructions  # nosec
    assert ".buildwright/framework/" in instructions  # nosec
    assert ".buildwright/codebase/" in instructions  # nosec
    assert "security-engineer" in instructions  # nosec
    assert "staff-engineer" in instructions  # nosec
    assert (
        "Red" in instructions and "Green" in instructions and "Refactor" in instructions
    )  # nosec
    assert (
        "Documentation is part of done" in instructions
        or "docs-as-done" in instructions
    )  # nosec
    assert "/bw-ship" in instructions  # nosec
    assert "Never for release" in instructions  # nosec
    assert "OpenSpec" in instructions  # nosec
    assert "tasks-to-issues" in instructions  # nosec


def test_get_agent_tools_registers_combined_skill_toolset() -> None:
    mock_toolset = MagicMock(__name__="SkillToolset")
    captured: list = []

    def _capture_combine(*bundles: list) -> list:
        captured.extend(bundles)
        return [tool for group in bundles for tool in group]

    with (
        patch(
            "issue_to_pr_agent.tools.tool_manager.build_combined_skill_toolset",
            return_value=mock_toolset,
        ) as mock_build,
        patch(
            "src.agents.org_skills_sync.register_skill_toolset",
        ),
        patch(
            "issue_to_pr_agent.tools.tool_manager.github_write_bundle",
            return_value=[],
        ),
        patch(
            "issue_to_pr_agent.tools.tool_manager.filesystem_write_bundle",
            return_value=[],
        ),
        patch(
            "issue_to_pr_agent.tools.tool_manager.agent_utilities_bundle",
            return_value=[],
        ),
        patch(
            "issue_to_pr_agent.tools.tool_manager.combine_tool_bundles",
            side_effect=_capture_combine,
        ),
        patch(
            "issue_to_pr_agent.tools.tool_manager.create_run_command_with_pr_redirect",
            return_value=MagicMock(__name__="run_command"),
        ),
    ):
        from issue_to_pr_agent.tools.tool_manager import (
            _LOCAL_SKILL_NAMES,
            _LOCAL_SKILLS_DIR,
            get_agent_tools,
        )

        tools = get_agent_tools()

    mock_build.assert_called_once()
    sources = mock_build.call_args.args
    assert (_LOCAL_SKILLS_DIR, _LOCAL_SKILL_NAMES) in sources  # nosec
    assert _LOCAL_SKILL_NAMES == ["buildwright"]  # nosec
    assert (_LOCAL_SKILLS_DIR / "buildwright" / "SKILL.md").is_file()  # nosec
    shared_names = sources[0][1]
    from src.config.settings import settings  # noqa: PLC0415

    for name in settings.SPEC_DIRECTORY_SKILL_NAMES:
        assert name in shared_names  # nosec
    assert tools[0] is mock_toolset  # nosec
