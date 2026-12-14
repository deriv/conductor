"""Issue-to-PR factory profile tests."""

from unittest.mock import MagicMock, patch

from scripts.issue_to_pr import run_issue_to_pr_agent as runner
from src.plugins.reflect_and_retry import ReflectAndRetryPlugin


def test_unattended_profile_keeps_openspec_and_drops_slack_prompt_blocks() -> None:
    from issue_to_pr_agent.agent import build_agent
    from issue_to_pr_agent.config.settings import settings

    with patch(
        "issue_to_pr_agent.agent.create_standard_agent",
        side_effect=lambda definition, logger: definition,
    ):
        interactive = build_agent()
        unattended = build_agent(unattended_ci=True)

    # OpenSpec ceremony applies to every request, on both profiles.
    expected = settings.ISSUE_TO_PR_INCLUDE_OPENSPEC_COMMANDS_BLOCK
    assert interactive.include_openspec_commands_block is expected
    assert unattended.include_openspec_commands_block is expected
    assert interactive.include_pdf_image_block is True
    assert unattended.include_pdf_image_block is False
    assert unattended.include_slack_card_block is False
    assert unattended.include_slack_thread_block is False


def test_github_actions_runner_registers_reflect_and_retry() -> None:
    built_runner = MagicMock()
    with (
        patch.object(runner, "_issue_runner", None),
        patch("google.adk.runners.Runner", return_value=built_runner) as runner_cls,
        patch("issue_to_pr_agent.agent.build_agent", return_value=MagicMock()),
        patch.object(runner, "_get_session_service", return_value=MagicMock()),
    ):
        assert runner._get_issue_runner() is built_runner

    plugins = runner_cls.call_args.kwargs["plugins"]
    assert any(isinstance(plugin, ReflectAndRetryPlugin) for plugin in plugins)
