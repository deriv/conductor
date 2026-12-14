"""Shared builder for read-only ADK agents."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .callbacks import StandardAgentCallbacks
from .factory import (
    AnthropicFactoryConfig,
    PromptDefinition,
    StandardAgentDefinition,
    create_standard_agent,
)


@dataclass(slots=True)
class ReadonlyAgentDefinition:
    """Definition for building a read-only agent via shared primitives."""

    package_dir: Path
    prompt_file: str
    agent_log_name: str
    prompt_loader: Callable[[Path], PromptDefinition]
    tool_provider: Callable[[], Sequence[Any]]
    model_config: AnthropicFactoryConfig
    callbacks: StandardAgentCallbacks
    instruction_builder: Callable[[str], str] | None = None
    handback_parent_name: str | None = None
    startup_hooks: tuple[Callable[[], None], ...] = ()
    config_logs: tuple[tuple[str, Any], ...] = ()
    success_message: str | None = None
    include_data_fidelity_block: bool = True
    include_mermaid_usage_block: bool = False
    include_pdf_report_block: bool = False
    include_slack_thread_block: bool = True


def build_readonly_agent(
    definition: ReadonlyAgentDefinition,
    logger: Any,  # noqa: ANN401
) -> Any:  # noqa: ANN401
    """Build a read-only agent using the shared standard-agent factory."""
    return create_standard_agent(
        StandardAgentDefinition(
            package_dir=definition.package_dir,
            prompt_file=definition.prompt_file,
            prompt_loader=definition.prompt_loader,
            tool_provider=definition.tool_provider,
            model_config=definition.model_config,
            callbacks=definition.callbacks,
            instruction_builder=definition.instruction_builder,
            handback_parent_name=definition.handback_parent_name,
            startup_hooks=definition.startup_hooks,
            initialization_message=(
                f"Initializing {definition.agent_log_name} Read-Only Agent..."
            ),
            configuration_message=(
                f"Configuring {definition.agent_log_name} Read-Only Agent..."
            ),
            config_logs=definition.config_logs,
            success_message=definition.success_message
            or f"{definition.agent_log_name} Read-Only Agent initialized successfully.",
            include_data_fidelity_block=definition.include_data_fidelity_block,
            include_mermaid_usage_block=definition.include_mermaid_usage_block,
            include_pdf_report_block=definition.include_pdf_report_block,
            include_slack_thread_block=definition.include_slack_thread_block,
        ),
        logger=logger,
    )
