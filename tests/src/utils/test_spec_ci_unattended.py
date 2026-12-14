"""CI-lean spec agent / spec-coder profile for ci_browser jobs."""

from unittest.mock import MagicMock, patch

import pytest

from src.utils.spec_ci_unattended import (
    CI_LEAN_AGENT_BUILDERS,
    ISSUE_TO_SPEC_CI_SKIP_PROMPT,
    MODIFY_PR_CI_SKIP_PROMPT,
    SPEC_AGENT_CI_TOOL_KWARGS,
    SPEC_CI_FACTORY_KWARGS,
    SPEC_CODER_CI_TOOL_KWARGS,
    SPEC_CODER_NON_UI_CI_TOOL_KWARGS,
    SPEC_TO_PR_CI_SKIP_PROMPT,
    merge_spec_agent_tool_kwargs,
    merge_spec_coder_tool_kwargs,
    overlay_unattended_spec_agents,
    spec_factory_kwargs,
)


def test_merge_kwargs_empty_when_interactive() -> None:
    assert merge_spec_agent_tool_kwargs(False) == {}
    assert merge_spec_coder_tool_kwargs(False) == {}


def test_merge_kwargs_ci_profile() -> None:
    assert merge_spec_agent_tool_kwargs(True) == SPEC_AGENT_CI_TOOL_KWARGS
    assert merge_spec_coder_tool_kwargs(True) == SPEC_CODER_CI_TOOL_KWARGS
    assert SPEC_CI_FACTORY_KWARGS["include_html_block"] is False
    assert "include_pdf_image_block" not in SPEC_CI_FACTORY_KWARGS


def test_ci_tool_kwargs_share_slack_drops() -> None:
    for key in (
        "include_posthog",
        "include_github_project_tools",
        "include_slack_surface",
    ):
        assert SPEC_AGENT_CI_TOOL_KWARGS[key] is False
        assert SPEC_CODER_CI_TOOL_KWARGS[key] is False
    assert SPEC_AGENT_CI_TOOL_KWARGS["include_grilling_skill"] is False
    assert SPEC_AGENT_CI_TOOL_KWARGS["include_openspec_commands_skill"] is True
    assert SPEC_AGENT_CI_TOOL_KWARGS["include_service_dependency_guide"] is True
    assert "include_grilling_skill" not in SPEC_CODER_CI_TOOL_KWARGS


def test_non_ui_coder_drops_visual_tools() -> None:
    for key in (
        "include_browser_tool",
        "include_figma",
        "include_playwright_skills",
        "include_playwright_runners",
        "include_visual_diff_tools",
    ):
        assert SPEC_CODER_NON_UI_CI_TOOL_KWARGS[key] is False


def test_spec_factory_kwargs_ci_overlays_interactive() -> None:
    interactive = {
        "include_html_block": True,
        "html_block": "canvas",
        "include_mermaid_usage_block": True,
    }
    slack = spec_factory_kwargs(False, interactive)
    assert slack == interactive
    ci = spec_factory_kwargs(True, interactive)
    assert ci["include_html_block"] is False
    assert ci["include_mermaid_usage_block"] is False
    assert ci["html_block"] == "canvas"


def test_ci_lean_builders_match_gha_force_agent_ids() -> None:
    ids = [agent_id for agent_id, _, _ in CI_LEAN_AGENT_BUILDERS]
    assert ids == [
        "discovery_agent_explore",
        "discovery_agent_verify",
        "spec_agent",
        "spec_coder_agent",
        "spec_coder_agent_non_ui",
        "modify_pr_agent",
        "issue_to_pr_agent",
        "code_reviewer_agent",
        "security_reviewer_agent",
    ]


def test_overlay_replaces_spec_agents() -> None:
    slack_spec = object()
    slack_coder = object()
    ci_spec = object()
    ci_coder = object()
    ci_coder_non_ui = object()
    ci_modify = object()
    ci_issue = object()
    ci_code_review = object()
    ci_security = object()
    ci_discovery_explore = object()
    ci_discovery_verify = object()
    discovery = object()
    modules = {
        "discovery_agent.agent": MagicMock(
            build_ci_explore_agent=MagicMock(return_value=ci_discovery_explore),
            build_ci_verify_agent=MagicMock(return_value=ci_discovery_verify),
        ),
        "spec_agent.agent": MagicMock(
            build_agent=MagicMock(return_value=ci_spec),
        ),
        "spec_coder_agent.agent": MagicMock(
            build_agent=MagicMock(return_value=ci_coder),
            build_non_ui_agent=MagicMock(return_value=ci_coder_non_ui),
        ),
        "modify_pr_agent.agent": MagicMock(
            build_agent=MagicMock(return_value=ci_modify),
        ),
        "issue_to_pr_agent.agent": MagicMock(
            build_agent=MagicMock(return_value=ci_issue),
        ),
        "code_reviewer.agent": MagicMock(
            build_agent=MagicMock(return_value=ci_code_review),
        ),
        "security_reviewer.agent": MagicMock(
            build_agent=MagicMock(return_value=ci_security),
        ),
    }
    with patch(
        "src.utils.spec_ci_unattended.importlib.import_module",
        side_effect=lambda name: modules[name],
    ):
        out = overlay_unattended_spec_agents(
            {
                "spec_agent": slack_spec,
                "spec_coder_agent": slack_coder,
                "discovery_agent": discovery,
            }
        )
        # Builds are lazy: no module is imported until the agent is first
        # accessed, so all accesses below stay inside the patch.
        modules["spec_agent.agent"].build_agent.assert_not_called()
        assert out["spec_agent"] is ci_spec
        assert out["discovery_agent_explore"] is ci_discovery_explore
        assert out["discovery_agent_verify"] is ci_discovery_verify
        assert out["spec_coder_agent"] is ci_coder
        assert out["spec_coder_agent_non_ui"] is ci_coder_non_ui
        assert out["modify_pr_agent"] is ci_modify
        assert out["issue_to_pr_agent"] is ci_issue
        assert out["code_reviewer_agent"] is ci_code_review
        assert out["security_reviewer_agent"] is ci_security
        assert out["discovery_agent"] is discovery
    modules["spec_agent.agent"].build_agent.assert_called_once_with(unattended_ci=True)
    modules["discovery_agent.agent"].build_ci_explore_agent.assert_called_once_with(
        unattended_ci=True
    )
    modules["discovery_agent.agent"].build_ci_verify_agent.assert_called_once_with(
        unattended_ci=True
    )
    modules["spec_coder_agent.agent"].build_agent.assert_called_once_with(
        unattended_ci=True
    )
    modules["spec_coder_agent.agent"].build_non_ui_agent.assert_called_once_with(
        unattended_ci=True
    )
    modules["modify_pr_agent.agent"].build_agent.assert_called_once_with(
        unattended_ci=True
    )
    modules["issue_to_pr_agent.agent"].build_agent.assert_called_once_with(
        unattended_ci=True
    )
    modules["code_reviewer.agent"].build_agent.assert_called_once_with(
        unattended_ci=True
    )
    modules["security_reviewer.agent"].build_agent.assert_called_once_with(
        unattended_ci=True
    )


def test_overlay_fails_loud_when_build_fails() -> None:
    slack_spec = MagicMock(name="slack_spec")
    with patch(
        "src.utils.spec_ci_unattended.importlib.import_module",
        side_effect=RuntimeError("boom"),
    ):
        out = overlay_unattended_spec_agents({"spec_agent": slack_spec})
        # Fail-loud is preserved, but deferred: the RuntimeError surfaces on
        # first access (i.e. when a job requests the agent) instead of at
        # overlay construction time.
        with pytest.raises(RuntimeError, match="failed to build unattended agent"):
            out["spec_agent"]


def test_skip_prompt_constants_name_the_dropped_surfaces() -> None:
    assert "HTML canvas" in ISSUE_TO_SPEC_CI_SKIP_PROMPT
    assert "reference-design-capture" in ISSUE_TO_SPEC_CI_SKIP_PROMPT
    assert (
        "Targeted rereads and further research remain available"
        in ISSUE_TO_SPEC_CI_SKIP_PROMPT
    )
    assert "visual-acceptance.yaml" in SPEC_TO_PR_CI_SKIP_PROMPT
    assert "Playwright" in SPEC_TO_PR_CI_SKIP_PROMPT
    assert "existing PR" in MODIFY_PR_CI_SKIP_PROMPT
