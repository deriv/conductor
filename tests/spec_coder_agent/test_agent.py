"""Regression test: Spec-based Coder Agent must set an explicit output-token ceiling.

Guards against silently falling back to ``ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS``
(32,678), which is too low for large multi-file code changes and previously
caused agent turns to truncate with no visible text.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from google.adk.models.llm_request import LlmRequest
from google.genai import types

from src.config.settings import settings


def test_spec_coder_agent_max_tokens_matches_settings() -> None:
    """The model's max_tokens comes from settings, not the low global default."""
    from spec_coder_agent.agent import root_agent

    max_tokens = root_agent.model._additional_args["max_tokens"]  # noqa: SLF001

    assert max_tokens == settings.SPEC_CODER_AGENT_MAX_TOKENS  # nosec
    assert max_tokens > settings.ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS  # nosec


def test_unattended_coder_does_not_inject_generic_openspec_journey() -> None:
    from spec_coder_agent.agent import build_agent

    with patch(
        "spec_coder_agent.agent.create_standard_agent",
        side_effect=lambda definition, logger: definition,
    ):
        definition = build_agent(unattended_ci=True)

    assert definition.include_openspec_commands_block is False


@pytest.mark.asyncio
@pytest.mark.parametrize("non_ui", [False, True])
async def test_ci_coder_removes_only_exact_duplicates_and_keeps_credentials(non_ui):
    from spec_coder_agent.agent import build_agent

    with patch(
        "spec_coder_agent.agent.create_standard_agent",
        side_effect=lambda definition, logger: definition,
    ):
        definition = build_agent(unattended_ci=True, non_ui=non_ui)
    body = "SHALL preserve every acceptance criterion.\n" * 500

    def read(content):
        return types.Content(
            role="user",
            parts=[
                types.Part(
                    function_response=types.FunctionResponse(
                        name="read_text_file",
                        response={"path": "/tmp/spec.md", "content": content},
                    )
                )
            ],
        )

    request = LlmRequest(
        contents=[read(body), read(body + "New requirement"), read(body)]
    )
    with patch(
        "spec_coder_agent.agent.inject_credentials_into_context", new_callable=AsyncMock
    ) as credentials:
        await definition.extra_before_model_callback(MagicMock(), request)
    assert credentials.await_count == (0 if non_ui else 1)
    assert (
        "duplicate_of_later_response"
        in request.contents[0].parts[0].function_response.response
    )
    assert (
        request.contents[1].parts[0].function_response.response["content"]
        == body + "New requirement"
    )
    assert request.contents[2].parts[0].function_response.response["content"] == body


def test_interactive_coder_retains_its_existing_callback():
    from spec_coder_agent.agent import build_agent, inject_credentials_into_context

    with patch(
        "spec_coder_agent.agent.create_standard_agent",
        side_effect=lambda definition, logger: definition,
    ):
        definition = build_agent()
    assert definition.extra_before_model_callback is inject_credentials_into_context
