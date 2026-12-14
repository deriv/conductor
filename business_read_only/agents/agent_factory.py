"""Factory for creating read-only business rules agents with configurable parameters."""

from dataclasses import dataclass
from pathlib import Path

from business_rules.callbacks.error_handling import handle_mcp_errors
from business_rules.utils import get_all_markdown_files, load_markdown_files
from src.agents import (
    ReadonlyAgentDefinition,
    StandardAgentCallbacks,
    build_readonly_agent,
    readonly_compatible_model_config,
)
from src.logging import get_logger

from ..config.settings import settings
from ..prompts.load_prompt import load_business_rules_agent_prompt
from ..tools.tool_manager import get_agent_tools

logger = get_logger(__name__)

_GORULES_DOCS_FALLBACK = (
    "Local GoRules documentation is not available. Refer to the official GoRules "
    "documentation at https://gorules.io/docs for JDM, decision table, expression "
    "language (ZEN) and hit-policy details, and rely on the rule files themselves "
    "as the source of truth."
)


@dataclass(slots=True)
class AgentConfig:
    """Configuration for creating a read-only GoRules agent."""

    prompt_file: str
    agent_log_name: str
    project_id: str = ""
    storage_scope: str = "gorules"
    allowed_file_prefix: str = "rules/version1/"


def _build_instruction(base_instruction: str) -> str:
    """Inject shared GoRules documentation into the read-only prompt."""
    gorules_docs_folder = settings.GORULES_DOCS_FOLDER
    logger.info(
        "searching_for_gorules_documentation_in",
        gorules_docs_folder=gorules_docs_folder,
    )
    gorules_doc_paths = get_all_markdown_files(gorules_docs_folder)
    gorules_docs = load_markdown_files(gorules_doc_paths)
    gorules_documentation = "\n\n---\n\n".join(doc.page_content for doc in gorules_docs)
    if not gorules_documentation:
        # Vendor documentation is not bundled with the repository. Operators can
        # populate GORULES_DOCS_FOLDER locally (see scripts/gorules/) if desired.
        logger.info(
            "gorules_documentation_not_found_using_fallback",
            gorules_docs_folder=gorules_docs_folder,
        )
        gorules_documentation = _GORULES_DOCS_FALLBACK

    return base_instruction.format(
        gorules_documentation=gorules_documentation,
    )


def create_readonly_agent(config: AgentConfig):
    """Create a read-only business rules agent with the given configuration."""
    # before_model_callback intentionally omitted: context summarization is
    # handled globally by ContextSummarizationPlugin registered on the runner.
    callbacks = StandardAgentCallbacks(
        before_tool_callback=handle_mcp_errors,
    )

    return build_readonly_agent(
        ReadonlyAgentDefinition(
            package_dir=Path(__file__).parent.parent,
            prompt_file=config.prompt_file,
            agent_log_name=config.agent_log_name,
            prompt_loader=load_business_rules_agent_prompt,
            tool_provider=lambda: get_agent_tools(  # noqa: E731
                project_id=config.project_id,
                storage_scope=config.storage_scope,
                allowed_file_prefix=config.allowed_file_prefix,
            ),
            model_config=readonly_compatible_model_config(
                model=settings.BUSINESS_READ_ONLY_LEAF_AGENT_MODEL,
                temperature=settings.BUSINESS_RULES_AGENT_TEMPERATURE,
                extra_headers=settings.BUSINESS_RULES_AGENT_EXTRA_HEADERS,
            ),
            callbacks=callbacks,
            instruction_builder=_build_instruction,
            handback_parent_name="business_rules_orchestrator",
            include_pdf_report_block=True,
            config_logs=(
                ("Agent Model", settings.BUSINESS_READ_ONLY_LEAF_AGENT_MODEL),
                ("Agent Temperature", settings.BUSINESS_RULES_AGENT_TEMPERATURE),
                ("Agent Extra Headers", settings.BUSINESS_RULES_AGENT_EXTRA_HEADERS),
                ("Storage Backend", "supabase"),
                ("Storage Scope", config.storage_scope),
                ("Project ID", config.project_id),
            ),
        ),
        logger=logger,
    )
