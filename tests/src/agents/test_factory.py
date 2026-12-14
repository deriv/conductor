"""Tests for shared standard-agent factory helpers."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.agents.callbacks import (
    StandardAgentCallbackConfig,
    build_standard_callbacks,
    chain_before_model_callbacks,
)
from src.agents.factory import (
    AnthropicFactoryConfig,
    StandardAgentDefinition,
    configure_git_user,
    create_standard_agent,
    readonly_compatible_model_config,
)


def _agent_prompt(call_kw: dict) -> str:
    """YAML instruction plus cached static blocks (ADK 2.8 split)."""
    return (
        f"{call_kw.get('instruction') or ''}{call_kw.get('static_instruction') or ''}"
    )


def test_build_standard_callbacks_uses_shared_context_builders() -> None:
    """The helper should build the MCP-error tool callback; context summarization is plugin-level."""
    with patch("src.agents.callbacks.make_handle_mcp_errors") as make_mcp_errors:
        callbacks = build_standard_callbacks(
            StandardAgentCallbackConfig(
                max_token_length=456,
            )
        )

    make_mcp_errors.assert_called_once_with(
        max_token_length=456, enable_tool_result_cache=False
    )
    assert callbacks.before_tool_callback is make_mcp_errors.return_value  # nosec
    assert callbacks.before_model_callback is None  # nosec: plugin handles summarization


def test_chain_before_model_callbacks_stops_after_first_response() -> None:
    """Once a callback returns a response, later callbacks should not run."""
    first = MagicMock(return_value=None)
    second_response = object()
    second = MagicMock(return_value=second_response)
    third = MagicMock(return_value=None)
    combined = chain_before_model_callbacks(first, None, second, third)

    response = asyncio.run(combined(MagicMock(), MagicMock()))

    assert response is second_response  # nosec
    first.assert_called_once()
    second.assert_called_once()
    third.assert_not_called()


@pytest.mark.asyncio
async def test_chain_before_model_callbacks_awaits_async_callbacks() -> None:
    """Later callbacks must not run until an async predecessor has finished."""
    order: list[str] = []

    async def first(callback_context: object, llm_request: object) -> None:
        order.append("first-start")
        await asyncio.sleep(0)
        order.append("first-done")
        return None

    def second(callback_context: object, llm_request: object) -> object:
        order.append("second")
        return object()

    combined = chain_before_model_callbacks(first, second)
    await combined(MagicMock(), MagicMock())
    assert order == ["first-start", "first-done", "second"]


def test_create_standard_agent_builds_agent_from_definition() -> None:
    """Factory should run hooks, build the model, and construct the ADK agent."""
    logger = MagicMock()
    startup_hook = MagicMock()
    prompt_loader = MagicMock(
        return_value=SimpleNamespace(
            agent_name="Test Agent",
            agent_description="Test Description",
            agent_instruction="base instruction",
        )
    )
    tool_provider = MagicMock(return_value=("tool-a", "tool-b"))
    before_tool_callback = MagicMock()
    before_model_callback = MagicMock()
    mock_built_model = MagicMock(name="adk_model")
    definition = StandardAgentDefinition(
        package_dir=Path("/tmp/example_agent"),
        prompt_file="agent_prompt.yaml",
        prompt_loader=prompt_loader,
        tool_provider=tool_provider,
        model_config=AnthropicFactoryConfig(
            model="openai/test-model",
            max_tokens=8192,
            temperature=0.2,
            extra_headers={"X-Test": "1"},
        ),
        callbacks=SimpleNamespace(
            before_tool_callback=before_tool_callback,
            before_model_callback=before_model_callback,
        ),
        instruction_builder=lambda base: f"{base} with formatting",
        startup_hooks=(startup_hook,),
        initialization_message="Initializing Test Agent...",
        configuration_message="Configuring Test Agent...",
        config_logs=(("Agent Model", "openai/test-model"),),
        log_tool_count=True,
        success_message="Test Agent initialized successfully.",
        agent_kwargs={"output_key": "result_key"},
        include_html_block=False,
    )

    with (
        patch(
            "src.config.model_factory.build_anthropic_model",
            return_value=mock_built_model,
        ) as build_am,
        patch("src.agents.factory.Agent") as agent_cls,
        patch("src.agents.long_term_memory.settings.ADK_MEMORY_SERVICE_ENABLED", False),
    ):
        created_agent = create_standard_agent(definition, logger=logger)

    prompt_loader.assert_called_once_with(
        Path("/tmp/example_agent/prompts/agent_prompt.yaml")
    )
    startup_hook.assert_called_once_with()
    tool_provider.assert_called_once_with()
    build_am.assert_called_once_with(
        model="openai/test-model",
        max_tokens=8192,
        extra_headers={"X-Test": "1"},
        temperature=0.2,
        max_retries=5,
        thinking_budget_tokens=None,
    )
    agent_cls.assert_called_once()
    call_kw = agent_cls.call_args.kwargs
    assert call_kw["name"] == "Test Agent"
    assert call_kw["model"] is mock_built_model
    assert call_kw["description"] == "Test Description"
    instr = _agent_prompt(call_kw)
    assert instr.startswith("base instruction with formatting")
    assert call_kw["instruction"] == ""
    assert "Data Fidelity" in call_kw["static_instruction"]
    assert "Publishing canvases" not in instr
    tool_names = [getattr(t, "__name__", t) for t in call_kw["tools"]]
    assert "tool-a" in tool_names  # nosec
    assert "tool-b" in tool_names  # nosec
    assert "design_and_publish_html" not in tool_names  # nosec
    assert call_kw["before_tool_callback"] is before_tool_callback
    from src.adk.artifact_loader import load_artifact_references

    assert call_kw["before_model_callback"] == [
        before_model_callback,
        load_artifact_references,
    ]
    assert "get_pdf_image" in tool_names  # nosec
    assert "search_agent_capabilities" in tool_names  # nosec
    assert "Viewing Staged PDF Images" in instr  # nosec
    assert "search_agent_capabilities" in instr  # nosec
    assert call_kw["output_key"] == "result_key"
    assert "after_model_callback" in call_kw
    assert created_agent is agent_cls.return_value  # nosec
    logger.info.assert_any_call(
        "agent_initialization_message",
        message="Initializing Test Agent...",
    )
    logger.info.assert_any_call(
        "agent_configuration_message",
        message="Configuring Test Agent...",
    )
    logger.info.assert_any_call(
        "agent_config", setting="Agent Model", value="openai/test-model"
    )
    # 2 from tool_provider + 4 from large_file_bundle + fetch_slack_thread
    # + get_pdf_image + search_agent_capabilities
    logger.info.assert_any_call("Agent tools configured", total_tools=9)
    logger.info.assert_any_call(
        "agent_success_message",
        message="Test Agent initialized successfully.",
    )


def test_create_standard_agent_keeps_state_placeholders_in_instruction() -> None:
    """Session-state `{placeholders}` stay dynamic so the static prefix can cache."""
    definition = _make_base_definition(
        prompt_loader=MagicMock(
            return_value=SimpleNamespace(
                agent_name="Test Agent",
                agent_description="Test Description",
                agent_instruction="Handle {ticket_id} today.",
            )
        )
    )
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
        patch("src.agents.long_term_memory.settings.ADK_MEMORY_SERVICE_ENABLED", False),
    ):
        create_standard_agent(definition, logger=MagicMock())

    call_kw = agent_cls.call_args.kwargs
    assert call_kw["instruction"] == "Handle {ticket_id} today."
    assert "{ticket_id}" not in call_kw["static_instruction"]
    assert "Data Fidelity" in call_kw["static_instruction"]


def test_create_standard_agent_wires_after_tool_callback_and_extra_before_model_callback() -> (
    None
):
    """agent_kwargs['after_tool_callback'] and extra_before_model_callback should reach Agent().

    Mirrors how spec_agent/agent.py and spec_coder_agent/agent.py opt into
    discovery_agent's screenshot-artifact saving (after_tool_callback) and
    credential-memory injection (extra_before_model_callback) without needing
    a dedicated callback style of their own.
    """
    logger = MagicMock()
    prompt_loader = MagicMock(
        return_value=SimpleNamespace(
            agent_name="Browser Agent",
            agent_description="Browser Description",
            agent_instruction="base instruction",
        )
    )
    tool_provider = MagicMock(return_value=("tool-a",))
    after_tool_callback = MagicMock(__name__="after_tool_callback")
    extra_before_model_callback = MagicMock(__name__="extra_before_model_callback")
    mock_built_model = MagicMock()
    definition = StandardAgentDefinition(
        package_dir=Path("/tmp/example_agent"),
        prompt_file="agent_prompt.yaml",
        prompt_loader=prompt_loader,
        tool_provider=tool_provider,
        model_config=AnthropicFactoryConfig(
            model="openai/test-model",
            max_tokens=8192,
            temperature=0.2,
            extra_headers={"X-Test": "1"},
        ),
        domain_hints="file paths",
        max_context_tokens=123,
        max_token_length=456,
        has_browser_tool=True,
        extra_before_model_callback=extra_before_model_callback,
        agent_kwargs={"after_tool_callback": after_tool_callback},
    )

    with (
        patch(
            "src.config.model_factory.build_anthropic_model",
            return_value=mock_built_model,
        ),
        patch("src.agents.factory.Agent") as agent_cls,
        patch("src.agents.long_term_memory.settings.ADK_MEMORY_SERVICE_ENABLED", False),
    ):
        create_standard_agent(definition, logger=logger)

    call_kw = agent_cls.call_args.kwargs
    assert call_kw["after_tool_callback"] is after_tool_callback  # nosec
    from src.adk.artifact_loader import load_artifact_references

    assert call_kw["before_model_callback"] == [
        extra_before_model_callback,
        load_artifact_references,
    ]


def test_create_standard_agent_builds_callbacks_and_git_hook_from_config() -> None:
    """Factory should support declarative callback and git-user configuration."""
    logger = MagicMock()
    prompt_loader = MagicMock(
        return_value=SimpleNamespace(
            agent_name="Configured Agent",
            agent_description="Configured Description",
            agent_instruction="base instruction",
        )
    )
    tool_provider = MagicMock(return_value=("tool-a",))
    callback_pair = SimpleNamespace(
        before_tool_callback=MagicMock(),
        before_model_callback=MagicMock(),
    )
    mock_built_model = MagicMock()
    definition = StandardAgentDefinition(
        package_dir=Path("/tmp/example_agent"),
        prompt_file="agent_prompt.yaml",
        prompt_loader=prompt_loader,
        tool_provider=tool_provider,
        model_config=AnthropicFactoryConfig(
            model="openai/test-model",
            max_tokens=4096,
            temperature=0.2,
            extra_headers={"X-Test": "1"},
        ),
        callback_config=StandardAgentCallbackConfig(
            max_token_length=456,
        ),
        git_user_config=("octocat", "octocat@example.com"),
    )

    with (
        patch(
            "src.agents.factory.build_standard_callbacks", return_value=callback_pair
        ) as build_callbacks,
        patch("src.agents.factory.configure_git_user") as configure_git,
        patch(
            "src.config.model_factory.build_anthropic_model",
            return_value=mock_built_model,
        ),
        patch("src.agents.factory.Agent") as agent_cls,
        patch("src.agents.long_term_memory.settings.ADK_MEMORY_SERVICE_ENABLED", False),
    ):
        created_agent = create_standard_agent(definition, logger=logger)

    build_callbacks.assert_called_once_with(definition.callback_config)
    configure_git.assert_called_once_with("octocat", "octocat@example.com", logger)
    agent_cls.assert_called_once()
    kw_git = agent_cls.call_args.kwargs
    assert kw_git["name"] == "Configured Agent"
    assert "Data Fidelity" in _agent_prompt(kw_git)
    tool_names = [getattr(t, "__name__", t) for t in kw_git["tools"]]
    assert "tool-a" in tool_names  # nosec
    assert created_agent is agent_cls.return_value  # nosec


def test_create_standard_agent_builds_callbacks_from_direct_fields() -> None:
    """Standard callback fields should be a first-class shorthand."""
    logger = MagicMock()
    prompt_loader = MagicMock(
        return_value=SimpleNamespace(
            agent_name="Configured Agent",
            agent_description="Configured Description",
            agent_instruction="base instruction",
        )
    )
    tool_provider = MagicMock(return_value=("tool-a",))
    callback_pair = SimpleNamespace(
        before_tool_callback=MagicMock(),
        before_model_callback=MagicMock(),
    )
    mock_built_model = MagicMock()
    definition = StandardAgentDefinition(
        package_dir=Path("/tmp/example_agent"),
        prompt_file="agent_prompt.yaml",
        prompt_loader=prompt_loader,
        tool_provider=tool_provider,
        model_config=AnthropicFactoryConfig(
            model="openai/test-model",
            max_tokens=8192,
            temperature=0.2,
            extra_headers={"X-Test": "1"},
        ),
        domain_hints="file paths",
        max_context_tokens=123,
        max_token_length=456,
    )

    with (
        patch(
            "src.agents.factory.build_standard_callbacks", return_value=callback_pair
        ) as build_callbacks,
        patch(
            "src.config.model_factory.build_anthropic_model",
            return_value=mock_built_model,
        ),
        patch("src.agents.factory.Agent") as agent_cls,
        patch("src.agents.long_term_memory.settings.ADK_MEMORY_SERVICE_ENABLED", False),
    ):
        create_standard_agent(definition, logger=logger)

    build_callbacks.assert_called_once_with(
        StandardAgentCallbackConfig(
            max_token_length=456,
            enable_tool_result_cache=True,
        )
    )
    agent_cls.assert_called_once()
    kw_direct = agent_cls.call_args.kwargs
    assert kw_direct["name"] == "Configured Agent"
    assert "Data Fidelity" in _agent_prompt(kw_direct)
    tool_names = [getattr(t, "__name__", t) for t in kw_direct["tools"]]
    assert "tool-a" in tool_names  # nosec


def test_create_standard_agent_rejects_both_callback_inputs() -> None:
    """Factory definition should not accept both callback styles at once."""
    definition = StandardAgentDefinition(
        package_dir=Path("/tmp/example_agent"),
        prompt_file="agent_prompt.yaml",
        prompt_loader=MagicMock(),
        tool_provider=MagicMock(),
        model_config=AnthropicFactoryConfig(
            model="openai/test-model",
            max_tokens=8192,
            temperature=0.2,
            extra_headers={},
        ),
        callbacks=MagicMock(),
        callback_config=StandardAgentCallbackConfig(
            max_token_length=456,
        ),
    )

    with pytest.raises(ValueError, match="only one callback style"):
        create_standard_agent(definition, logger=MagicMock())


def test_create_standard_agent_requires_callback_input() -> None:
    """Factory definition should require one callback source."""
    definition = StandardAgentDefinition(
        package_dir=Path("/tmp/example_agent"),
        prompt_file="agent_prompt.yaml",
        prompt_loader=MagicMock(),
        tool_provider=MagicMock(),
        model_config=AnthropicFactoryConfig(
            model="openai/test-model",
            max_tokens=8192,
            temperature=0.2,
            extra_headers={},
        ),
    )

    with pytest.raises(
        ValueError,
        match="requires callbacks, callback_config, or direct callback fields",
    ):
        create_standard_agent(definition, logger=MagicMock())


def test_create_standard_agent_requires_max_token_length_for_direct_fields() -> None:
    """Providing max_token_length triggers the direct-field path and builds callback config."""
    logger = MagicMock()
    callback_pair = SimpleNamespace(
        before_tool_callback=MagicMock(),
        before_model_callback=None,
    )
    definition = StandardAgentDefinition(
        package_dir=Path("/tmp/example_agent"),
        prompt_file="agent_prompt.yaml",
        prompt_loader=MagicMock(
            return_value=SimpleNamespace(
                agent_name="Agent",
                agent_description="Desc",
                agent_instruction="instr",
            )
        ),
        tool_provider=MagicMock(return_value=[]),
        model_config=AnthropicFactoryConfig(
            model="openai/test-model",
            max_tokens=8192,
            temperature=0.2,
            extra_headers={},
        ),
        max_token_length=512,
    )

    with (
        patch(
            "src.agents.factory.build_standard_callbacks", return_value=callback_pair
        ) as build_callbacks,
        patch(
            "src.config.model_factory.build_anthropic_model", return_value=MagicMock()
        ),
        patch("src.agents.factory.Agent"),
    ):
        create_standard_agent(definition, logger=logger)

    build_callbacks.assert_called_once_with(
        StandardAgentCallbackConfig(max_token_length=512, enable_tool_result_cache=True)
    )


def test_configure_git_user_warns_when_identity_missing() -> None:
    """Missing git identity should be treated as a soft warning."""
    logger = MagicMock()

    configure_git_user(None, None, logger)

    logger.warning.assert_called_once_with(
        "git_config_skipped_missing_env",
        reason="GITHUB_USERNAME or GIT_USER_EMAIL not set",
    )


def test_readonly_compatible_model_config_returns_anthropic_factory() -> None:
    """Read-only helpers wrap ``AnthropicFactoryConfig`` (LiteLLM at build)."""
    with patch("src.agents.factory.app_settings") as mock_s:
        mock_s.ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS = 8192
        mock_s.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_RETRIES = 3
        cfg = readonly_compatible_model_config(
            model="claude-haiku-4-5",
            temperature=0.0,
            extra_headers={"H": "1"},
        )
        assert isinstance(cfg, AnthropicFactoryConfig)  # nosec
        assert cfg.model == "claude-haiku-4-5"  # nosec
        assert cfg.max_tokens == 8192  # nosec
        assert cfg.max_retries == 3  # nosec
        assert cfg.temperature == 0.0  # nosec
        assert dict(cfg.extra_headers) == {"H": "1"}  # nosec


def _make_base_definition(**overrides: object) -> StandardAgentDefinition:
    """Return a minimal StandardAgentDefinition for testing block injection."""
    kwargs: dict[str, object] = {
        "package_dir": Path("/tmp/example_agent"),
        "prompt_file": "agent_prompt.yaml",
        "prompt_loader": MagicMock(
            return_value=SimpleNamespace(
                agent_name="Test Agent",
                agent_description="Test Description",
                agent_instruction="base instruction",
            )
        ),
        "tool_provider": MagicMock(return_value=[]),
        "model_config": AnthropicFactoryConfig(
            model="openai/test-model",
            max_tokens=8192,
            temperature=0.2,
            extra_headers={},
        ),
        "callbacks": SimpleNamespace(
            before_tool_callback=MagicMock(),
            before_model_callback=MagicMock(),
        ),
    }
    kwargs.update(overrides)
    return StandardAgentDefinition(**kwargs)  # type: ignore[arg-type]


def test_agent_html_block_present_when_include_html_block_set() -> None:
    """Canvas-publishing guidance and tool are injected when include_html_block=True."""
    definition = _make_base_definition(
        tool_provider=MagicMock(return_value=[]),
        include_html_block=True,
    )
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
    ):
        create_standard_agent(definition, logger=MagicMock())

    instr = _agent_prompt(agent_cls.call_args.kwargs)
    assert "Publishing canvases" in instr  # nosec
    tool_names = [
        getattr(t, "__name__", None) for t in agent_cls.call_args.kwargs["tools"]
    ]
    assert "design_and_publish_html" in tool_names  # nosec


def test_agent_html_block_absent_by_default() -> None:
    """Canvas guidance and tool must not appear unless include_html_block is set."""
    definition = _make_base_definition()
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
    ):
        create_standard_agent(definition, logger=MagicMock())

    instr = _agent_prompt(agent_cls.call_args.kwargs)
    assert "Publishing canvases" not in instr  # nosec
    tool_names = [
        getattr(t, "__name__", None) for t in agent_cls.call_args.kwargs["tools"]
    ]
    assert "design_and_publish_html" not in tool_names  # nosec


def test_agent_html_block_override() -> None:
    """A custom html_block replaces the default AGENT_HTML_BLOCK."""
    from src.agents.factory import SPEC_AGENT_HTML_BLOCK

    definition = _make_base_definition(
        include_html_block=True,
        html_block=SPEC_AGENT_HTML_BLOCK,
    )
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
    ):
        create_standard_agent(definition, logger=MagicMock())

    instr = _agent_prompt(agent_cls.call_args.kwargs)
    assert "Publishing spec canvases (optional)" in instr  # nosec
    assert "A canvas is available, not required" in instr  # nosec
    assert "Use it only when a visual canvas adds real value" not in instr  # nosec


def test_evidence_based_report_block_absent_by_default() -> None:
    """EVIDENCE_BASED_REPORT_BLOCK must not appear unless the flag is set."""
    definition = _make_base_definition()
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
    ):
        create_standard_agent(definition, logger=MagicMock())

    instr = _agent_prompt(agent_cls.call_args.kwargs)
    assert "Evidence-Based Reporting" not in instr  # nosec


def test_evidence_based_report_block_present_when_opted_in() -> None:
    """EVIDENCE_BASED_REPORT_BLOCK must appear in the instruction when the flag is True."""
    definition = _make_base_definition(include_evidence_based_report_block=True)
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
    ):
        create_standard_agent(definition, logger=MagicMock())

    instr = _agent_prompt(agent_cls.call_args.kwargs)
    assert "Evidence-Based Reporting" in instr  # nosec
    assert "fabricate to fill a template" in instr  # nosec


def test_long_term_memory_injected_when_enabled() -> None:
    """Factory should inject load_memory, prompt block, and save callback when enabled."""
    existing_cb = MagicMock(__name__="existing_cleanup")
    definition = _make_base_definition(
        agent_kwargs={"after_agent_callback": existing_cb},
    )
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
        patch("src.agents.long_term_memory.settings.ADK_MEMORY_SERVICE_ENABLED", True),
    ):
        create_standard_agent(definition, logger=MagicMock())

    tools = agent_cls.call_args.kwargs["tools"]
    tool_names = [getattr(t, "__name__", None) for t in tools]
    assert "load_memory" in tool_names  # nosec
    instr = _agent_prompt(agent_cls.call_args.kwargs)
    assert "Long-Term Memory" in instr  # nosec
    assert agent_cls.call_args.kwargs["after_agent_callback"] is not None  # nosec
    assert agent_cls.call_args.kwargs["after_agent_callback"] is not existing_cb  # nosec


def test_long_term_memory_skipped_when_disabled() -> None:
    """Factory should not inject memory when ADK_MEMORY_SERVICE_ENABLED is false."""
    definition = _make_base_definition()
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
        patch("src.agents.long_term_memory.settings.ADK_MEMORY_SERVICE_ENABLED", False),
    ):
        create_standard_agent(definition, logger=MagicMock())

    tools = agent_cls.call_args.kwargs["tools"]
    tool_names = [getattr(t, "__name__", None) for t in tools]
    assert "load_memory" not in tool_names  # nosec
    instr = _agent_prompt(agent_cls.call_args.kwargs)
    assert "Long-Term Memory" not in instr  # nosec
    assert "after_agent_callback" not in agent_cls.call_args.kwargs  # nosec


def test_long_term_memory_save_callback_without_existing() -> None:
    """Agents without an existing after_agent callback still get memory save."""
    definition = _make_base_definition()
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
        patch("src.agents.long_term_memory.settings.ADK_MEMORY_SERVICE_ENABLED", True),
    ):
        create_standard_agent(definition, logger=MagicMock())

    assert "after_agent_callback" in agent_cls.call_args.kwargs  # nosec


def test_openspec_commands_block_present_when_flag_set() -> None:
    """Core Profile OpenSpec block is injected when include_openspec_commands_block=True."""
    from src.agents.factory import OPENSPEC_COMMANDS_BLOCK

    definition = _make_base_definition(
        tool_provider=MagicMock(return_value=[]),
        include_openspec_commands_block=True,
    )
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
    ):
        create_standard_agent(definition, logger=MagicMock())

    instr = _agent_prompt(agent_cls.call_args.kwargs)
    assert "OpenSpec default flow (Core Profile)" in instr  # nosec
    assert "/opsx:propose" in instr  # nosec
    assert "/opsx:apply" in instr  # nosec
    assert "/opsx:sync" in instr  # nosec
    assert OPENSPEC_COMMANDS_BLOCK.strip()[:40] in instr  # nosec


def test_openspec_commands_block_absent_by_default() -> None:
    """OpenSpec commands block must not appear unless the flag is set."""
    definition = _make_base_definition()
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
    ):
        create_standard_agent(definition, logger=MagicMock())

    instr = _agent_prompt(agent_cls.call_args.kwargs)
    assert "OpenSpec default flow (Core Profile)" not in instr  # nosec


def test_handback_capable_agents_get_capability_search_tool() -> None:
    """Factory injects search_agent_capabilities when handback is enabled."""
    definition = _make_base_definition()
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
        patch("src.agents.long_term_memory.settings.ADK_MEMORY_SERVICE_ENABLED", False),
    ):
        create_standard_agent(definition, logger=MagicMock())

    call_kw = agent_cls.call_args.kwargs
    tool_names = [getattr(t, "__name__", t) for t in call_kw["tools"]]
    assert "search_agent_capabilities" in tool_names  # nosec
    assert "search_agent_capabilities" in _agent_prompt(call_kw)  # nosec


def test_agent_tool_agents_do_not_get_capability_search() -> None:
    """AgentTool-wrapped agents (no handback) must not expose the fallback."""
    definition = _make_base_definition(include_handback_block=False)
    mock_built_model = MagicMock()

    with (
        patch.object(AnthropicFactoryConfig, "build", return_value=mock_built_model),
        patch("src.agents.factory.Agent") as agent_cls,
        patch("src.agents.long_term_memory.settings.ADK_MEMORY_SERVICE_ENABLED", False),
    ):
        create_standard_agent(definition, logger=MagicMock())

    call_kw = agent_cls.call_args.kwargs
    tool_names = [getattr(t, "__name__", t) for t in call_kw["tools"]]
    assert "search_agent_capabilities" not in tool_names  # nosec
    assert "search_agent_capabilities" not in _agent_prompt(call_kw)  # nosec
