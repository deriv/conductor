"""Business rules agent."""

from pathlib import Path

# Import telemetry first to ensure instrumentation happens before other imports
from src import telemetry  # noqa: F401 # isort: skip

from src.agents.factory import (
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.logging import get_logger

from .config.settings import settings
from .config.validation import validate_adk_url_security
from .prompts.load_prompt import load_business_rules_agent_prompt
from .tools.tool_manager import get_agent_tools
from .utils import (
    get_all_markdown_files,
    load_markdown_files,
)

logger = get_logger(__name__)


def _build_instruction(base_instruction: str) -> str:
    """Inject runtime docs and repository metadata into the prompt."""
    logger.debug("loading_gorules_best_practices")
    gorules_best_practices_paths = get_all_markdown_files(
        settings.GORULES_BEST_PRACTICES_FOLDER
    )
    gorules_best_practices_docs = load_markdown_files(gorules_best_practices_paths)
    all_gorules_docs = "\n\n---\n\n".join(
        doc.page_content for doc in gorules_best_practices_docs
    )
    logger.debug(
        "gorules_best_practices_loaded", count=len(gorules_best_practices_docs)
    )
    max_chars = settings.GORULES_BEST_PRACTICES_MAX_CHARS
    if max_chars is not None and max_chars > 0 and len(all_gorules_docs) > max_chars:
        all_gorules_docs = (
            all_gorules_docs[:max_chars]
            + "\n\n[... GoRules best-practices documentation truncated to respect GORULES_BEST_PRACTICES_MAX_CHARS ...]"
        )

    return base_instruction.format(
        github_org=settings.GITHUB_ORG,
        github_username=settings.GITHUB_USERNAME,
        business_rules_github_repository=settings.BUSINESS_RULES_GITHUB_REPOSITORY,
        gorules_best_practices=all_gorules_docs,
        staging_branch=settings.BUSINESS_RULES_STAGING_BRANCH,
        production_branch=settings.BUSINESS_RULES_PRODUCTION_BRANCH,
    )


root_agent = create_standard_agent(
    StandardAgentDefinition(
        package_dir=Path(__file__).parent,
        prompt_file="agent_prompt.yaml",
        prompt_loader=load_business_rules_agent_prompt,
        tool_provider=get_agent_tools,
        model_config=switchable_anthropic_agent_model_config(
            model=settings.BUSINESS_RULES_AGENT_MODEL,
            temperature=settings.BUSINESS_RULES_AGENT_TEMPERATURE,
            extra_headers=settings.BUSINESS_RULES_AGENT_EXTRA_HEADERS,
            # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env cap).
            max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
        ),
        domain_hints="file paths, branch names, repository names",
        max_context_tokens=settings.MAX_CONTEXT_TOKENS,
        max_token_length=settings.MAX_TOKEN_LENGTH,
        instruction_builder=_build_instruction,
        startup_hooks=(validate_adk_url_security,),
        initialization_message="Initializing Business Rules Agent...",
        configuration_message="Configuring Business Rules Agent...",
        config_logs=(
            ("Agent Model", settings.BUSINESS_RULES_AGENT_MODEL),
            ("Agent Temperature", settings.BUSINESS_RULES_AGENT_TEMPERATURE),
            ("Agent Extra Headers", settings.BUSINESS_RULES_AGENT_EXTRA_HEADERS),
            ("Target GitHub Org", settings.GITHUB_ORG),
            ("GitHub Username", settings.GITHUB_USERNAME),
            (
                "GitHub Repository",
                settings.BUSINESS_RULES_GITHUB_REPOSITORY,
            ),
        ),
        log_tool_count=True,
        success_message="Business Rules Agent initialized successfully.",
        include_mermaid_usage_block=True,
        include_pdf_report_block=True,
        include_html_block=True,
    ),
    logger=logger,
)
