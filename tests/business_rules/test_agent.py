"""Tests for the business rules agent."""

import importlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import business_rules.agent


def test_business_rules_agent_creates_root_agent_via_factory() -> None:
    """business_rules.agent delegates agent construction to the shared factory."""
    original_module = sys.modules.pop("business_rules.agent", None)
    mock_agent_instance = MagicMock(name="root_agent")
    mock_create = MagicMock(return_value=mock_agent_instance)

    try:
        with patch("src.agents.factory.create_standard_agent", mock_create):
            import business_rules.agent as agent_module  # noqa: PLC0415

        mock_create.assert_called_once()
        definition = mock_create.call_args.args[0]

        assert definition.prompt_file == "agent_prompt.yaml"  # nosec
        assert definition.log_tool_count is True  # nosec
        assert "branch" in definition.domain_hints.lower()  # nosec
        assert definition.instruction_builder is agent_module._build_instruction  # nosec  # noqa: SLF001
        assert agent_module.root_agent is mock_agent_instance  # nosec
    finally:
        # Restore the real module so other tests importing business_rules.agent
        # (e.g. slack_orchestrator's sub-agent wiring) don't see this mocked
        # root_agent left cached in sys.modules. ``import business_rules.agent``
        # also rebinds the ``agent`` attribute on the ``business_rules`` package,
        # so that must be restored too or a stale mock module lingers there.
        if original_module is not None:
            sys.modules["business_rules.agent"] = original_module
            business_rules.agent = original_module
        else:
            sys.modules.pop("business_rules.agent", None)
            if hasattr(business_rules, "agent"):
                del business_rules.agent


def test_business_rules_agent_prompt_loading_failure() -> None:
    """Test that if prompt loading fails, the agent setup propagates the error."""
    # We must mock the side effects to prevent actual execution during the error case
    with (
        patch("business_rules.agent.get_logger"),
        patch("business_rules.config.validation.validate_adk_url_security"),
        patch("business_rules.config.settings.settings", MagicMock()),
        patch(
            "business_rules.prompts.load_prompt.load_business_rules_agent_prompt",
            side_effect=FileNotFoundError("Prompt file missing"),
        ),
    ):
        with pytest.raises(FileNotFoundError, match="Prompt file missing"):
            importlib.reload(business_rules.agent)


def test_build_instruction_injects_markdown_and_settings() -> None:
    """_build_instruction loads GoRules docs and formats settings into the prompt."""
    settings_mock = MagicMock()
    settings_mock.GORULES_BEST_PRACTICES_FOLDER = "/mock/best/folder"
    settings_mock.GORULES_BEST_PRACTICES_MAX_CHARS = None
    settings_mock.GITHUB_ORG = "Production-Org"
    settings_mock.GITHUB_USERNAME = "octocat"
    settings_mock.BUSINESS_RULES_GITHUB_REPOSITORY = "mock-repo"
    settings_mock.BUSINESS_RULES_STAGING_BRANCH = "staging"
    settings_mock.BUSINESS_RULES_PRODUCTION_BRANCH = "main"

    docs = [
        SimpleNamespace(page_content="Doc A"),
        SimpleNamespace(page_content="Doc B"),
    ]

    with (
        patch.object(business_rules.agent, "settings", settings_mock),
        patch.object(
            business_rules.agent, "get_all_markdown_files", return_value=["/path/1.md"]
        ) as get_markdown,
        patch.object(
            business_rules.agent, "load_markdown_files", return_value=docs
        ) as load_markdown,
    ):
        instruction = business_rules.agent._build_instruction(  # noqa: SLF001
            "Instruction with {github_org} and {gorules_best_practices}"
        )

    get_markdown.assert_called_once_with("/mock/best/folder")
    load_markdown.assert_called_once_with(["/path/1.md"])
    assert "Production-Org" in instruction  # nosec
    assert "Doc A" in instruction  # nosec
    assert "Doc B" in instruction  # nosec


def test_build_instruction_truncates_when_over_max_chars() -> None:
    """_build_instruction truncates GoRules docs that exceed the configured max length."""
    settings_mock = MagicMock()
    settings_mock.GORULES_BEST_PRACTICES_FOLDER = "/mock/best/folder"
    settings_mock.GORULES_BEST_PRACTICES_MAX_CHARS = 5
    settings_mock.GITHUB_ORG = "mock-org"
    settings_mock.GITHUB_USERNAME = "octocat"
    settings_mock.BUSINESS_RULES_GITHUB_REPOSITORY = "mock-repo"
    settings_mock.BUSINESS_RULES_STAGING_BRANCH = "staging"
    settings_mock.BUSINESS_RULES_PRODUCTION_BRANCH = "main"

    docs = [SimpleNamespace(page_content="This is way more than five characters")]

    with (
        patch.object(business_rules.agent, "settings", settings_mock),
        patch.object(
            business_rules.agent, "get_all_markdown_files", return_value=["/path/1.md"]
        ),
        patch.object(business_rules.agent, "load_markdown_files", return_value=docs),
    ):
        instruction = business_rules.agent._build_instruction(  # noqa: SLF001
            "Instruction with {gorules_best_practices}"
        )

    assert "[... GoRules best-practices documentation truncated" in instruction  # nosec
