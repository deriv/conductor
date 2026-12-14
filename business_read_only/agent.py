"""Read-only business rules orchestrator agent."""

from pathlib import Path

# Import telemetry first to ensure instrumentation happens before other imports
from . import telemetry  # noqa: F401 # isort: skip

from google.adk.agents import Agent

from business_rules.callbacks.error_handling import (
    handle_mcp_errors,
)
from src.adk.artifact_loader import load_artifact_references
from src.adk.handback import HANDBACK_PROMPT_TEMPLATE
from src.agents.factory import (
    AGENT_HTML_BLOCK,
    LARGE_FILE_BLOCK,
    PDF_IMAGE_BLOCK,
    business_read_only_orchestrator_adk_model,
)
from src.agents.long_term_memory import (
    inject_memory_instruction,
    inject_memory_tools,
    wrap_memory_after_agent_callback,
    wrap_memory_before_agent_callback,
)
from src.callbacks.cost_tracking import track_llm_turn_cost_after_model
from src.config.settings import settings as src_settings
from src.logging import get_logger
from src.tools.agent_capability_search import search_agent_capabilities
from src.tools.clickup import fetch_clickup_task_description
from src.tools.csv_slack_tool import post_file_to_slack
from src.tools.html_designer import design_and_publish_html
from src.tools.staged_file_reader import read_staged_file
from src.tools.staged_pdf_image_reader import get_pdf_image

from .agents.business_agent import business_read_only_agent
from .config.settings import settings
from .prompts.load_prompt import load_business_rules_agent_prompt

logger = get_logger(__name__)
logger.info("initializing_read_only_business_rules_orchestrator")

# Load orchestrator prompt configuration
PROMPT_FILE = Path(__file__).parent / "prompts" / "orchestrator_prompt.yaml"
prompt_data = load_business_rules_agent_prompt(PROMPT_FILE)
ORCHESTRATOR_INSTRUCTION = inject_memory_instruction(
    prompt_data.agent_instruction
    + "\n\n"
    + LARGE_FILE_BLOCK
    + "\n\n"
    + PDF_IMAGE_BLOCK
    + "\n\n"
    + AGENT_HTML_BLOCK
    + "\n\n"
    + HANDBACK_PROMPT_TEMPLATE.format(parent_name="engineer_manager")
)
ORCHESTRATOR_NAME = prompt_data.agent_name
ORCHESTRATOR_DESCRIPTION = prompt_data.agent_description

root_agent = Agent(
    name=ORCHESTRATOR_NAME,
    model=business_read_only_orchestrator_adk_model(
        model=src_settings.BUSINESS_READ_ONLY_ORCHESTRATOR_MODEL,
        temperature=settings.BUSINESS_RULES_AGENT_TEMPERATURE,
        extra_headers=settings.BUSINESS_RULES_AGENT_EXTRA_HEADERS,
    ),
    description=ORCHESTRATOR_DESCRIPTION,
    instruction=ORCHESTRATOR_INSTRUCTION,
    tools=inject_memory_tools(
        [
            fetch_clickup_task_description,
            read_staged_file,
            get_pdf_image,
            post_file_to_slack,
            design_and_publish_html,
            search_agent_capabilities,
        ]
    ),
    sub_agents=[
        business_read_only_agent,
    ],
    before_tool_callback=handle_mcp_errors,
    # Context summarization is handled globally by ContextSummarizationPlugin
    # registered on the runner — no agent-level handle_context_length here.
    before_model_callback=[load_artifact_references],
    after_model_callback=track_llm_turn_cost_after_model,
    before_agent_callback=wrap_memory_before_agent_callback(None),
    after_agent_callback=wrap_memory_after_agent_callback(None),
)

logger.info("read_only_business_rules_orchestrator_initialized_successful")
