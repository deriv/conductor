"""System Analysis Agent — orchestrator."""

from pathlib import Path

# Import telemetry first to ensure instrumentation happens before other imports
from src import telemetry  # noqa: F401 # isort: skip

from google.adk.agents import Agent

from src.adk.artifact_loader import load_artifact_references
from src.adk.handback import HANDBACK_PROMPT_TEMPLATE
from src.agents.factory import (
    AGENT_HTML_BLOCK,
    LARGE_FILE_BLOCK,
    PDF_IMAGE_BLOCK,
    PDF_REPORT_BLOCK,
    switchable_anthropic_agent_model_config,
)
from src.agents.long_term_memory import (
    inject_memory_instruction,
    inject_memory_tools,
    wrap_memory_after_agent_callback,
    wrap_memory_before_agent_callback,
)
from src.callbacks.cost_tracking import track_llm_turn_cost_after_model
from src.logging import get_logger
from src.tools.agent_capability_search import search_agent_capabilities
from src.tools.card_tool import generate_and_send_card
from src.tools.chart_tool import generate_and_send_chart
from src.tools.csv_slack_tool import post_file_to_slack
from src.tools.current_date import get_current_date
from src.tools.html_designer import design_and_publish_html
from src.tools.pdf_report_tool import generate_pdf_report
from src.tools.staged_file_reader import read_staged_file
from src.tools.staged_pdf_image_reader import get_pdf_image

from .agents.incident_io_analyst import incident_io_analyst
from .agents.traffic_system_analyst import traffic_system_analyst
from .config.settings import settings
from .prompts.load_prompt import load_system_analysis_agent_prompt

logger = get_logger(__name__)
logger.info("initializing_system_analysis_orchestrator")

_PROMPT_FILE = Path(__file__).parent / "prompts" / "orchestrator_prompt.yaml"
_prompt_data = load_system_analysis_agent_prompt(_PROMPT_FILE)
_yaml_instruction = _prompt_data.agent_instruction
_static_instruction = (
    LARGE_FILE_BLOCK
    + "\n\n"
    + PDF_IMAGE_BLOCK
    + "\n\n"
    + PDF_REPORT_BLOCK
    + "\n\n"
    + AGENT_HTML_BLOCK
    + "\n\n"
    + HANDBACK_PROMPT_TEMPLATE.format(
        parent_name="engineer_manager",
    )
)
_static_instruction = inject_memory_instruction(_static_instruction)

# Attach domain specialists as single-turn sub-agents so the orchestrator LLM
# can call one or more of them in a single inference turn. ADK wraps
# mode='single_turn' children as tools and runs them inline (no nested Runner).
# When multiple tools are called in the same response turn, ADK executes them
# concurrently — enabling parallel investigation of multi-domain incidents.

_SPECIALISTS = [
    incident_io_analyst,
    traffic_system_analyst,
]

root_agent = Agent(
    name=_prompt_data.agent_name,
    model=switchable_anthropic_agent_model_config(
        model=settings.INCIDENT_INVESTIGATION_ORCHESTRATOR_MODEL,
        temperature=settings.INCIDENT_INVESTIGATION_ORCHESTRATOR_TEMPERATURE,
        extra_headers=settings.INCIDENT_INVESTIGATION_ORCHESTRATOR_EXTRA_HEADERS,
        # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env cap).
        max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
    ).build(),
    description=_prompt_data.agent_description,
    instruction=_yaml_instruction,
    static_instruction=_static_instruction,
    sub_agents=_SPECIALISTS,
    tools=inject_memory_tools(
        [  # type: ignore[arg-type]
            get_current_date,
            generate_and_send_chart,
            generate_and_send_card,
            generate_pdf_report,
            read_staged_file,
            get_pdf_image,
            post_file_to_slack,
            design_and_publish_html,
            search_agent_capabilities,
        ]
    ),
    disallow_transfer_to_peers=True,
    before_model_callback=[load_artifact_references],
    after_model_callback=track_llm_turn_cost_after_model,
    before_agent_callback=wrap_memory_before_agent_callback(None),
    after_agent_callback=wrap_memory_after_agent_callback(None),
)

logger.info("system_analysis_orchestrator_initialized_successfully")
