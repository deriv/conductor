"""Tests for the shared read-only agent factory."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.agents.readonly_factory import (  # noqa: E402
    ReadonlyAgentDefinition,
    build_readonly_agent,
)


def _tool_names(tools: list[object]) -> list[str]:
    """Return comparable tool names for functions and tool objects."""
    # getattr default is eager; AgentTool has .name but not __name__.
    return [
        tool.name if hasattr(tool, "name") else tool.__name__  # type: ignore[attr-defined]
        for tool in tools
    ]


def test_build_readonly_agent_wraps_standard_factory() -> None:
    """The shared helper should translate readonly definitions into standard ones."""
    logger = MagicMock()
    sentinel_agent = object()
    definition = ReadonlyAgentDefinition(
        package_dir=Path("/tmp/readonly_agent"),
        prompt_file="agent_prompt.yaml",
        agent_log_name="ReadOnly Test",
        prompt_loader=MagicMock(),
        tool_provider=MagicMock(),
        model_config=SimpleNamespace(),
        callbacks=SimpleNamespace(
            before_tool_callback=MagicMock(),
            before_model_callback=MagicMock(),
        ),
        instruction_builder=MagicMock(),
        startup_hooks=(MagicMock(),),
        config_logs=(("Repository", "your-org/example"),),
        success_message="Read-only agent ready.",
    )

    with patch(
        "src.agents.readonly_factory.create_standard_agent",
        return_value=sentinel_agent,
    ) as create_standard_agent_mock:
        created_agent = build_readonly_agent(definition, logger=logger)

    assert created_agent is sentinel_agent  # nosec
    standard_definition = create_standard_agent_mock.call_args.args[0]
    assert standard_definition.package_dir == Path("/tmp/readonly_agent")  # nosec
    assert standard_definition.prompt_file == "agent_prompt.yaml"  # nosec
    assert standard_definition.prompt_loader is definition.prompt_loader  # nosec
    assert standard_definition.tool_provider is definition.tool_provider  # nosec
    assert standard_definition.model_config is definition.model_config  # nosec
    assert standard_definition.callbacks is definition.callbacks  # nosec
    assert standard_definition.instruction_builder is definition.instruction_builder  # nosec
    assert standard_definition.startup_hooks == definition.startup_hooks  # nosec
    assert standard_definition.config_logs == definition.config_logs  # nosec
    assert (
        standard_definition.initialization_message
        == "Initializing ReadOnly Test Read-Only Agent..."
    )  # nosec
    assert (
        standard_definition.configuration_message
        == "Configuring ReadOnly Test Read-Only Agent..."
    )  # nosec
    assert standard_definition.success_message == "Read-only agent ready."  # nosec


def test_business_readonly_factory_delegates_to_shared_builder() -> None:
    """Business read-only factory should assemble a shared readonly definition."""
    import business_read_only.agents.agent_factory as factory

    config = factory.AgentConfig(
        prompt_file="agent_prompt.yaml",
        agent_log_name="GoRules",
        project_id="test-project",
    )
    sentinel_agent = object()

    with (
        patch.object(
            factory, "build_readonly_agent", return_value=sentinel_agent
        ) as build_mock,
    ):
        created_agent = factory.create_readonly_agent(config)

    assert created_agent is sentinel_agent  # nosec
    definition = build_mock.call_args.args[0]
    assert definition.agent_log_name == "GoRules"  # nosec
    assert definition.prompt_file == "agent_prompt.yaml"  # nosec
    assert definition.package_dir == Path(factory.__file__).parent.parent  # nosec
    assert definition.instruction_builder is factory._build_instruction  # nosec
    assert definition.handback_parent_name == "business_rules_orchestrator"  # nosec
    built_tools = definition.tool_provider()
    expected_tools = factory.get_agent_tools(project_id="test-project")
    assert _tool_names(built_tools) == _tool_names(expected_tools)  # nosec


def test_api_builder_readonly_factory_delegates_to_shared_builder() -> None:
    """API Builder read-only factory should assemble a shared readonly definition."""
    import api_builder_read_only.agents.agent_factory as factory

    config = factory.AgentConfig(
        prompt_file="agent_prompt.yaml",
        agent_log_name="BuildShip",
        branch="your-service-production",
    )
    sentinel_agent = object()

    with patch.object(
        factory, "build_readonly_agent", return_value=sentinel_agent
    ) as build_mock:
        created_agent = factory.create_readonly_agent(config)

    assert created_agent is sentinel_agent  # nosec
    definition = build_mock.call_args.args[0]
    assert definition.agent_log_name == "BuildShip"  # nosec
    assert definition.prompt_file == "agent_prompt.yaml"  # nosec
    assert definition.package_dir == Path(factory.__file__).parent.parent  # nosec
    built_tools = definition.tool_provider()
    expected_tools = factory.get_agent_tools(branch="your-service-production")
    assert _tool_names(built_tools) == _tool_names(expected_tools)  # nosec
