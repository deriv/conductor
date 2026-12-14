"""Regression test: Spec Agent must set an explicit output-token ceiling.

Guards against silently falling back to ``ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS``
(32,678), which is too low for large OpenSpec proposal/spec/design outputs and
previously caused agent turns to truncate with no visible text.
"""

from unittest.mock import patch

from src.config.settings import settings


def test_spec_agent_max_tokens_matches_settings() -> None:
    """The model's max_tokens comes from settings, not the low global default."""
    from spec_agent.agent import root_agent

    max_tokens = root_agent.model._additional_args["max_tokens"]  # noqa: SLF001

    assert max_tokens == settings.SPEC_AGENT_MAX_TOKENS  # nosec
    assert max_tokens > settings.ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS  # nosec


def test_unattended_planner_uses_loop_guard_without_file_cache_reinjection() -> None:
    from spec_agent.agent import _unattended_before_model, build_agent

    with patch(
        "spec_agent.agent.create_standard_agent",
        side_effect=lambda definition, logger: definition,
    ):
        definition = build_agent(unattended_ci=True)

    assert definition.has_browser_tool is True
    assert definition.extra_before_model_callback is _unattended_before_model
    assert definition.include_openspec_commands_block is False
