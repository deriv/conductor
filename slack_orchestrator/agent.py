"""Slack Orchestrator Agent."""

import inspect
from pathlib import Path

from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest

# Import telemetry first
from business_read_only import telemetry  # noqa: F401
from business_rules.callbacks.error_handling import handle_mcp_errors
from src.adk.artifact_loader import load_artifact_references
from src.adk.callback_context import callback_agent
from src.adk.handback import chain_after_model_callbacks
from src.agents.factory import (
    AGENT_HTML_BLOCK,
    CURRENT_DATE_TOOL_BLOCK,
    LARGE_FILE_BLOCK,
    PDF_IMAGE_BLOCK,
    switchable_anthropic_agent_model_config,
)
from src.agents.long_term_memory import (
    auto_inject_memories,
    inject_memory_instruction,
    inject_memory_tools,
    wrap_memory_after_agent_callback,
    wrap_memory_before_agent_callback,
)
from src.callbacks.cost_tracking import track_llm_turn_cost_after_model
from src.cron.tools import (
    create_cron_job,
    delete_cron_job,
    get_cron_job,
    list_cron_jobs,
    run_cron_job,
    search_cron_jobs,
    update_cron_job,
)
from src.dynamic_workflows.tool import run_dynamic_agent_workflow
from src.logging import get_logger
from src.tools.access_request_tool import create_conductor_access_request
from src.tools.agent_capability_search import search_agent_capabilities
from src.tools.bundles import _slack_research_agent_tool
from src.tools.card_tool import generate_and_send_card
from src.tools.chart_tool import generate_and_send_chart
from src.tools.clickup import fetch_clickup_task_description
from src.tools.csv_slack_tool import post_file_to_slack
from src.tools.current_date import get_current_date
from src.tools.html_designer import design_and_publish_html
from src.tools.slack_thread_tool import fetch_slack_thread
from src.tools.slack_toolkit import PHASE1_TOOLS, PHASE2_TOOLS
from src.tools.staged_file_reader import read_staged_file
from src.tools.staged_pdf_image_reader import get_pdf_image

from .callbacks import authorization_callback, make_access_request_tool_gate
from .config.settings import settings
from .prompts.load_prompt import load_slack_orchestrator_prompt
from .specialists import (
    agent_sub_agents,
    build_stub_sub_agents,
    clone_orchestrator,
    clone_specialist,
    known_specialist_names,
    replace_stub_with_real,
    set_agent_sub_agents,
)

logger = get_logger(__name__)
logger.info("initializing_slack_orchestrator_agent")

# Load prompt configuration
PROMPT_FILE = Path(__file__).parent / "prompts" / "orchestrator_prompt.yaml"
prompt_data = load_slack_orchestrator_prompt(PROMPT_FILE)
AGENT_INSTRUCTION = inject_memory_instruction(
    prompt_data.agent_instruction
    + LARGE_FILE_BLOCK
    + PDF_IMAGE_BLOCK
    + CURRENT_DATE_TOOL_BLOCK
    + AGENT_HTML_BLOCK
)
AGENT_NAME = prompt_data.agent_name
AGENT_DESCRIPTION = prompt_data.agent_description
# Read-only prompt templates
READ_ONLY_INTRO = prompt_data.read_only_intro or ""
READ_ONLY_DELEGATION_PROTOCOL = prompt_data.read_only_delegation_protocol or ""
READ_ONLY_IMPORTANT_NOTES = prompt_data.read_only_important_notes or ""
READ_ONLY_ENVIRONMENT_PROTECTION = prompt_data.read_only_environment_protection or ""
READ_ONLY_MANAGERIAL_GUIDELINES = prompt_data.read_only_managerial_guidelines or ""
READ_ONLY_MANDATORY_WORKFLOW = prompt_data.read_only_mandatory_workflow or ""


def _get_dynamic_instruction_for_user(
    original_instruction, allowed_agents, access_level
):
    """Generate dynamic orchestrator instruction based on user's allowed agents.

    This function filters the original prompt to only include agents the user has access to,
    ensuring the orchestrator only sees and suggests agents they can actually use.

    The function is data-driven and uses AGENT_NAME_MAP to identify agents. New agents
    can be added by:
    1. Adding them to AGENT_NAME_MAP in settings
    2. Adding their section to the orchestrator_prompt.yaml with format:
       **N. Agent Name**
       - **Agent Name:** `agent_name`

    Args:
        original_instruction: The full orchestrator instruction text
        allowed_agents: List of allowed agent authorization names or "all" for full access
        access_level: User's access level ("read" or "write")

    Returns:
        Filtered instruction text containing only the agents the user has access to

    """
    # If user has full access, return original instruction
    if allowed_agents == "all":
        return original_instruction

    # Build reverse mapping: authorization_name -> agent_name
    # This allows us to find agent sections by looking for "**Agent Name:** `agent_name`"
    # Uses AGENT_NAME_MAP from settings - no hardcoded mappings needed
    auth_to_agent_name = {}
    for agent_name, auth_name in settings.AGENT_NAME_MAP.items():
        auth_to_agent_name.setdefault(auth_name, agent_name)

    # Find the "Your Team of Engineers" section
    lines = original_instruction.split("\n")
    team_section_start = None
    team_section_end = None

    for i, line in enumerate(lines):
        if "### Your Team of Engineers" in line:
            team_section_start = i
        elif (
            team_section_start is not None
            and line.startswith("### ")
            and "Team of Engineers" not in line
        ):
            team_section_end = i
            break

    if team_section_start is None:
        # Fallback: if we can't find the section, return original
        logger.warning("auth_could_not_find_your_team_of_engineers_section_in_prompt")
        return original_instruction

    if team_section_end is None:
        team_section_end = len(lines)

    # Extract agent sections by finding "**Agent Name:** `agent_name`" patterns
    # This is more flexible than hardcoded headers - works for any agent format
    # New agents just need to be in AGENT_NAME_MAP and follow the prompt format
    import re

    agent_sections = {}  # Maps auth_name -> section text
    section_boundaries = []  # List of (start_idx, end_idx, auth_name) tuples

    # First pass: find all agent sections by locating "**Agent Name:** `agent_name`" markers
    for i in range(team_section_start + 1, team_section_end):
        line = lines[i]

        # Look for "**Agent Name:** `agent_name`" pattern
        agent_name_match = re.search(r"\*\*Agent Name:\*\*\s*`([^`]+)`", line)
        if agent_name_match:
            found_agent_name = agent_name_match.group(1)

            # Reverse lookup: find auth_name for this agent_name
            current_auth_name = None
            for auth_name, mapped_agent_name in auth_to_agent_name.items():
                if mapped_agent_name == found_agent_name:
                    current_auth_name = auth_name
                    break

            if current_auth_name:
                # Find the section header (look backwards for "**N. " pattern)
                section_start_idx = i
                for j in range(i - 1, team_section_start, -1):
                    if re.match(r"^\s*\*\*\d+\.", lines[j].strip()):
                        section_start_idx = j
                        break

                # Find the section end (next agent section or end of team section)
                section_end_idx = team_section_end
                for j in range(i + 1, team_section_end):
                    # Check if this is the start of another agent section
                    if re.search(r"\*\*Agent Name:\*\*\s*`([^`]+)`", lines[j]):
                        section_end_idx = j
                        # Look backwards for its header
                        for k in range(j - 1, team_section_start, -1):
                            if re.match(r"^\s*\*\*\d+\.", lines[k].strip()):
                                section_end_idx = k
                                break
                        break

                section_boundaries.append(
                    (section_start_idx, section_end_idx, current_auth_name)
                )
            else:
                logger.debug(
                    "auth_agent_not_found_in_auth_mapping_skipping",
                    found_agent_name=found_agent_name,
                )

    # Extract sections based on boundaries
    for start_idx, end_idx, auth_name in section_boundaries:
        agent_sections[auth_name] = "\n".join(lines[start_idx:end_idx])

    # Build filtered instruction with only allowed agents
    if not isinstance(allowed_agents, list) or not allowed_agents:
        # No allowed agents - use read-only fallback
        return _get_filtered_instruction_for_readonly(original_instruction)

    # For read-only access, use configured read-only agents from settings
    # This ensures read-only users only see agents explicitly configured for them
    if access_level == "read":
        # Filter allowed_agents to only include those in ORCHESTRATOR_READ_ONLY_AGENTS
        configured_read_only_agents = list(
            settings.ORCHESTRATOR_READ_ONLY_AGENTS.keys()
        )
        filtered_allowed_agents = [
            auth_name
            for auth_name in allowed_agents
            if auth_name in configured_read_only_agents
        ]

        # If no configured read-only agents match, use fallback
        if not filtered_allowed_agents:
            logger.warning(
                "auth_no_configured_read_only_agents_found_for_allowed_agents",
                allowed_agents=allowed_agents,
            )
            return _get_filtered_instruction_for_readonly(original_instruction)

        # Use filtered list
        allowed_agents = filtered_allowed_agents

    # Collect allowed agent sections in the order they appear in allowed_agents
    filtered_agent_sections = []
    agent_number = 1
    for auth_name in allowed_agents:
        if auth_name in agent_sections:
            section = agent_sections[auth_name]
            # Renumber the agent section header
            lines_section = section.split("\n")
            if lines_section and lines_section[0].strip().startswith("**"):
                # Replace number pattern at the start of the first line
                original_header = lines_section[0]
                new_header = re.sub(
                    r"^\*\*\d+\.", f"**{agent_number}.", original_header.strip()
                )
                lines_section[0] = new_header
                section = "\n".join(lines_section)
            filtered_agent_sections.append(section)
            agent_number += 1

    if not filtered_agent_sections:
        # No matching agents found - use read-only fallback
        return _get_filtered_instruction_for_readonly(original_instruction)

    # Rebuild the instruction
    # Keep everything before "Your Team of Engineers"
    before_team = "\n".join(lines[: team_section_start + 1])
    # Add filtered agent sections
    team_section = "\n\n".join(filtered_agent_sections)
    # Keep everything after the team section
    after_team = "\n".join(lines[team_section_end:])

    filtered_instruction = f"{before_team}\n\n{team_section}\n\n{after_team}"

    logger.debug(
        "dynamic_instruction_generated",
        agent_count=len(allowed_agents)
        if isinstance(allowed_agents, list)
        else allowed_agents,
        included_agent_count=len(agent_sections)
        if isinstance(allowed_agents, list)
        else 0,
        filtered_agent_count=len(filtered_agent_sections),
    )

    return filtered_instruction


def _get_filtered_instruction_for_readonly(original_instruction):
    """Generate dynamic orchestrator instruction for read-only users.

    This function builds a filtered prompt based on ORCHESTRATOR_READ_ONLY_AGENTS
    from settings, extracting agent sections from the original prompt and using
    template sections from the YAML file.

    Args:
        original_instruction: The full orchestrator instruction text

    Returns:
        Filtered instruction text containing only the configured read-only agents

    """
    # Get configured read-only agents from settings
    read_only_agents = list(settings.ORCHESTRATOR_READ_ONLY_AGENTS.keys())
    if not read_only_agents:
        logger.warning("auth_no_read_only_agents_configured_in_orchestrator_read_onl")
        # Fallback to default read-only agents if available
        read_only_agents = ["business_read_only", "api_builder_readonly"]

    # Extract agent sections from the original prompt
    agent_sections = _extract_agent_sections_from_prompt(original_instruction)

    # Build the team section with only read-only agents
    team_sections = []
    agent_number = 1
    for auth_name in read_only_agents:
        if auth_name in agent_sections:
            section = agent_sections[auth_name]
            # Renumber the agent section header
            import re

            lines_section = section.split("\n")
            if lines_section and lines_section[0].strip().startswith("**"):
                original_header = lines_section[0]
                new_header = re.sub(
                    r"^\*\*\d+\.", f"**{agent_number}.", original_header.strip()
                )
                lines_section[0] = new_header
                section = "\n".join(lines_section)
            team_sections.append(section)
            agent_number += 1

    if not team_sections:
        logger.warning("auth_no_agent_sections_found_for_read_only_agents_using_fall")
        # Fallback: generate sections from the agent registry for configured read-only agents
        from src.config.agent_registry import (
            build_orchestrator_sections_for_agents,
            get_agent_by_auth_name,
        )

        fallback_agent_ids = [
            agent.agent_id
            for auth in read_only_agents
            if (agent := get_agent_by_auth_name(auth)) is not None
        ]
        team_sections = build_orchestrator_sections_for_agents(fallback_agent_ids) or [
            # Last-resort static fallback if registry lookup also fails
            "**Business Rules Analyst (Read-Only)**\n"
            "- **Agent Name:** `business_rules_readonly_agent`\n"
            "- **Specialization:** Analysis and explanation of existing business logic.",
        ]

    # Build the complete instruction using templates from YAML
    team_section_text = "\n\n".join(team_sections)

    # Use templates from YAML, with fallbacks if not available
    intro = (
        READ_ONLY_INTRO
        or "You are the **Engineer Manager**, the technical lead and orchestrator for this engineering team."
    )
    delegation_protocol = (
        READ_ONLY_DELEGATION_PROTOCOL
        or "### Delegation Protocol\n\nFollow the standard delegation protocol."
    )
    important_notes = (
        READ_ONLY_IMPORTANT_NOTES
        or "### Important Notes for Read-Only Access\n\nYou have read-only access to certain agents."
    )
    environment_protection = (
        READ_ONLY_ENVIRONMENT_PROTECTION
        or "### Environment & Configuration Protection (CRITICAL SECURITY)\n\n**NEVER DISCLOSE ANY ENVIRONMENT OR CONFIGURATION DETAILS**"
    )
    managerial_guidelines = (
        READ_ONLY_MANAGERIAL_GUIDELINES
        or "### Managerial Guidelines\n\nBe professional, efficient, and helpful."
    )
    mandatory_workflow = (
        READ_ONLY_MANDATORY_WORKFLOW
        or "### Mandatory Workflow\n\nFollow the standard workflow for user messages."
    )

    readonly_instruction = f"""{intro}

### Your Team of Engineers

{team_section_text}

{delegation_protocol}

{important_notes}

{environment_protection}

{managerial_guidelines}

{mandatory_workflow}
"""

    logger.debug(
        "readonly_instruction_generated",
        read_only_agent_count=len(read_only_agents),
        agent_sections_found=len(team_sections),
    )

    return readonly_instruction


def _extract_agent_sections_from_prompt(original_instruction):
    """Extract agent sections from the prompt.

    Returns a mapping of auth_name -> section text for all agents.

    Args:
        original_instruction: The full orchestrator instruction text

    Returns:
        Dictionary mapping auth_name to section text

    """
    import re

    # Build reverse mapping: authorization_name -> agent_name
    auth_to_agent_name = {}
    for agent_name, auth_name in settings.AGENT_NAME_MAP.items():
        auth_to_agent_name.setdefault(auth_name, agent_name)

    # Find the "Your Team of Engineers" section
    lines = original_instruction.split("\n")
    team_section_start = None
    team_section_end = None

    for i, line in enumerate(lines):
        if "### Your Team of Engineers" in line:
            team_section_start = i
        elif (
            team_section_start is not None
            and line.startswith("### ")
            and "Team of Engineers" not in line
        ):
            team_section_end = i
            break

    if team_section_start is None:
        return {}

    if team_section_end is None:
        team_section_end = len(lines)

    # Extract agent sections by finding "**Agent Name:** `agent_name`" patterns
    agent_sections = {}  # Maps auth_name -> section text
    section_boundaries = []  # List of (start_idx, end_idx, auth_name) tuples

    # First pass: find all agent sections by locating "**Agent Name:** `agent_name`" markers
    for i in range(team_section_start + 1, team_section_end):
        line = lines[i]

        # Look for "**Agent Name:** `agent_name`" pattern
        agent_name_match = re.search(r"\*\*Agent Name:\*\*\s*`([^`]+)`", line)
        if agent_name_match:
            found_agent_name = agent_name_match.group(1)

            # Reverse lookup: find auth_name for this agent_name
            current_auth_name = None
            for auth_name, mapped_agent_name in auth_to_agent_name.items():
                if mapped_agent_name == found_agent_name:
                    current_auth_name = auth_name
                    break

            if current_auth_name:
                # Find the section header (look backwards for "**N. " pattern)
                section_start_idx = i
                for j in range(i - 1, team_section_start, -1):
                    if re.match(r"^\s*\*\*\d+\.", lines[j].strip()):
                        section_start_idx = j
                        break

                # Find the section end (next agent section or end of team section)
                section_end_idx = team_section_end
                for j in range(i + 1, team_section_end):
                    # Check if this is the start of another agent section
                    if re.search(r"\*\*Agent Name:\*\*\s*`([^`]+)`", lines[j]):
                        section_end_idx = j
                        # Look backwards for its header
                        for k in range(j - 1, team_section_start, -1):
                            if re.match(r"^\s*\*\*\d+\.", lines[k].strip()):
                                section_end_idx = k
                                break
                        break

                section_boundaries.append(
                    (section_start_idx, section_end_idx, current_auth_name)
                )

    # Extract sections based on boundaries
    for start_idx, end_idx, auth_name in section_boundaries:
        agent_sections[auth_name] = "\n".join(lines[start_idx:end_idx])

    return agent_sections


def _extract_agent_display_names(original_instruction):
    """Extract agent display names and agent names from the prompt.

    Returns a mapping of auth_name -> (display_name, agent_name) for all agents.

    Args:
        original_instruction: The full orchestrator instruction text

    Returns:
        Dictionary mapping auth_name to tuple of (display_name, agent_name)

    """
    import re

    # Build reverse mapping: authorization_name -> agent_name
    auth_to_agent_name = {}
    for agent_name, auth_name in settings.AGENT_NAME_MAP.items():
        auth_to_agent_name.setdefault(auth_name, agent_name)

    # Find the "Your Team of Engineers" section
    lines = original_instruction.split("\n")
    team_section_start = None
    team_section_end = None

    for i, line in enumerate(lines):
        if "### Your Team of Engineers" in line:
            team_section_start = i
        elif (
            team_section_start is not None
            and line.startswith("### ")
            and "Team of Engineers" not in line
        ):
            team_section_end = i
            break

    if team_section_start is None:
        return {}

    if team_section_end is None:
        team_section_end = len(lines)

    # Extract agent display names and agent names
    agent_info = {}  # Maps auth_name -> (display_name, agent_name)

    for i in range(team_section_start + 1, team_section_end):
        line = lines[i]

        # Look for section header (starts with **N. Display Name)
        header_match = re.match(r"^\s*\*\*\d+\.\s*(.+?)\s*\*\*", line)
        if header_match:
            display_name = header_match.group(1).strip()

            # Look ahead for "**Agent Name:** `agent_name`"
            for j in range(i + 1, min(i + 10, team_section_end)):
                agent_name_match = re.search(
                    r"\*\*Agent Name:\*\*\s*`([^`]+)`", lines[j]
                )
                if agent_name_match:
                    found_agent_name = agent_name_match.group(1)

                    # Find which auth_name this agent_name maps to
                    for auth_name, mapped_agent_name in auth_to_agent_name.items():
                        if mapped_agent_name == found_agent_name:
                            agent_info[auth_name] = (display_name, found_agent_name)
                            break
                    break

    return agent_info


_ACCESS_REQUEST_ONLY_INSTRUCTIONS = """

### ACCESS REQUEST ONLY MODE

This user does **not** have Conductor bot access yet. You may help them submit an **Conductor access request for themselves** or **for a colleague they @mention** when requesting access on someone else's behalf.

**STRICT RULES:**
1. **Only** use `create_conductor_access_request` — no other tools, no sub-agents, no cron, ClickUp, charts, or Slack thread fetch.
2. **Requestee:** Use `me`/`myself` for self-requests. When the user names someone else who needs access — via Slack @mention, email, or phrasing like “request access for @colleague”, “for @colleague”, or “@colleague needs Conductor access” — that person is the **requestee**, not the message sender. Never show the requestee as “You” / the requester when another person is clearly named for access.
3. Collect **read** vs **write** access level and optional reason; present a short plan with the correct requestee and get explicit confirmation before calling the tool.
4. For **any other request**, politely explain they can only request Conductor access here (or use App Home → Request access for the Google form).

"""


def _get_authorization_instructions(allowed_agents, access_level) -> str:
    """Generate authorization-aware instructions based on user's access level.

    Args:
        allowed_agents: List of allowed agent names or "all" for full access
        access_level: User's access level ("read" or "write")

    Returns:
        Authorization instructions string, or empty string if full access

    """
    if access_level == "access_request":
        return _ACCESS_REQUEST_ONLY_INSTRUCTIONS

    if allowed_agents == "all":
        # User has full access - no restrictions needed
        return ""

    # Extract agent information from the prompt
    agent_info = _extract_agent_display_names(AGENT_INSTRUCTION)

    # Build available agents list from allowed_agents
    available_agents = []
    if isinstance(allowed_agents, list):
        for auth_name in allowed_agents:
            if auth_name in agent_info:
                display_name, agent_name = agent_info[auth_name]
                available_agents.append(f"{display_name} - `{agent_name}`")
            elif auth_name in settings.ORCHESTRATOR_READ_ONLY_AGENTS:
                # Use configured description if available
                description = settings.ORCHESTRATOR_READ_ONLY_AGENTS[auth_name]
                # Try to extract agent name from AGENT_NAME_MAP
                agent_name = None
                for (
                    mapped_agent_name,
                    mapped_auth_name,
                ) in settings.AGENT_NAME_MAP.items():
                    if mapped_auth_name == auth_name:
                        agent_name = mapped_agent_name
                        break
                if agent_name:
                    available_agents.append(f"{description} - `{agent_name}`")
                else:
                    available_agents.append(description)

    if not available_agents:
        return ""

    agents_list = "\n".join(f"- {agent}" for agent in available_agents)

    # Build list of restricted agents (all agents NOT in allowed_agents)
    restricted_agents = []
    all_auth_names = set(settings.AGENT_NAME_MAP.values())

    if isinstance(allowed_agents, list):
        restricted_auth_names = all_auth_names - set(allowed_agents)
        for auth_name in restricted_auth_names:
            if auth_name in agent_info:
                display_name, agent_name = agent_info[auth_name]
                restricted_agents.append(f"❌ {display_name} - `{agent_name}`")

    restricted_agents_list = (
        "\n   ".join(restricted_agents) if restricted_agents else "   (none)"
    )

    if access_level == "write":
        return f"""
### USER ACCESS RESTRICTIONS

The user has write access to the following agents only:
{agents_list}

Delegate only to these agents and respect each tool's authorization checks.
Do not offer or invoke agents outside this list. Write operations within the
listed agents are permitted, subject to their normal confirmation rules.
"""

    return f"""

### ⚠️ CRITICAL: USER ACCESS RESTRICTIONS

**IMPORTANT:** The user you are interacting with has **{access_level} access** (NOT full write access).

**AVAILABLE AGENTS FOR THIS USER:**
{agents_list}

**STRICT RESTRICTIONS - YOU MUST FOLLOW THESE:**
1. **ONLY mention or suggest agents from the available list above.**
2. **DO NOT mention, reference, or suggest ANY agents that require write access**, including:
   {restricted_agents_list}
3. **When the user requests write operations:**
   - Politely explain that you can only help with read-only analysis and explanation tasks
   - Offer to use available read-only agents to explain existing logic instead
   - Do NOT suggest they need write access or mention write-access agents
4. **Focus on read-only tasks:**
   - Explaining existing business rules
   - Analyzing current logic
   - Providing insights about how the system currently works
   - Answering questions about existing functionality

**When delegating:**
- ONLY delegate to agents in the available list above
- If the user's request requires write access, explain limitations and offer read-only alternatives
- Never mention or suggest write-access agents as options
"""


async def combined_before_model_callback(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> None:
    """Handle authorization and context length in a combined callback.

    Runs authorization check first, then injects authorization-aware instructions,
    dynamically filters sub-agents based on user access, then handles context length.
    Must be awaited so auth finishes before instruction injection / filtering.
    """
    # First check authorization (will raise AgentAuthorizationError if denied)
    await authorization_callback(callback_context, llm_request)

    # Get auth_ctx from callback_context.state (set by authorization_callback)

    auth_ctx = callback_context.state.get("auth_context")

    # Inject authorization-aware instructions and enforce restrictions
    from .callbacks import AgentAuthorizationError

    logger.debug(
        "auth_retrieved_auth_ctx_from_callback_context_state", auth_ctx=auth_ctx
    )
    if auth_ctx:
        allowed_agents = auth_ctx.get("allowed_agents")
        team_filter = settings.orchestrator_team_filter_list
        if allowed_agents == "all" and team_filter:
            allowed_agents = team_filter
            logger.info(
                "[Orchestrator] ORCHESTRATOR_AGENT_TEAM_FILTER active — %d agent(s)",
                len(team_filter),
            )
        access_level = auth_ctx.get("access_level", "unknown")
        user_email = auth_ctx.get("user_email", "unknown")

        # Get the current agent being invoked
        current_agent = callback_agent(callback_context)
        if current_agent:
            agent_name = getattr(current_agent, "name", None)
            raw_allowed_agents = auth_ctx.get("allowed_agents")

            # Shared Slack threads reuse one orchestrator singleton. Restore the full
            # agent catalog before applying per-user filters for this turn.
            if (
                agent_name == settings.ORCHESTRATOR_AGENT_NAME
                and auth_ctx.get("access_level") == "write"
                and raw_allowed_agents == "all"
            ):
                _restore_orchestrator_agent_catalog(current_agent)
                logger.info(
                    "[Auth] Restored full orchestrator catalog for write user %s",
                    user_email,
                )

            # If this is the orchestrator and the effective allow-list is not "all", filter.
            if (
                agent_name == settings.ORCHESTRATOR_AGENT_NAME
                and allowed_agents != "all"
            ):
                if isinstance(allowed_agents, list):
                    # Filter sub-agents to only include those the user has access to
                    original_sub_agents = agent_sub_agents(current_agent)
                    if original_sub_agents:
                        filtered_sub_agents = []
                        for sub_agent in original_sub_agents:
                            sub_agent_name = getattr(sub_agent, "name", None)
                            if sub_agent_name:
                                auth_agent_name = settings.AGENT_NAME_MAP.get(
                                    sub_agent_name, sub_agent_name
                                )
                                if auth_agent_name in allowed_agents:
                                    filtered_sub_agents.append(sub_agent)
                                else:
                                    logger.debug(
                                        f"[Auth] Filtered out agent '{auth_agent_name}' from sub-agents "
                                        f"for user {user_email} (allowed: {allowed_agents})"
                                    )

                        # Update the orchestrator's sub-agents list dynamically
                        set_agent_sub_agents(current_agent, filtered_sub_agents)
                        logger.info(
                            f"[Auth] Dynamically filtered sub-agents for {user_email}: "
                            f"{[getattr(a, 'name', 'unknown') for a in filtered_sub_agents]}"
                        )

                        # Also modify the agent's instruction to remove unauthorized agent descriptions
                        # This ensures the model doesn't see descriptions of agents they can't access
                        # Generate dynamic prompt based on user's allowed agents
                        filtered_instruction = _get_dynamic_instruction_for_user(
                            AGENT_INSTRUCTION, allowed_agents, access_level
                        )

                        # Try multiple attribute names that ADK might use
                        if hasattr(current_agent, "_instruction"):
                            current_agent._instruction = filtered_instruction
                        if hasattr(current_agent, "instruction"):
                            current_agent.instruction = filtered_instruction
                        if hasattr(current_agent, "_config") and hasattr(
                            current_agent._config, "instruction"
                        ):
                            current_agent._config.instruction = filtered_instruction

                        logger.info(
                            f"[Auth] Generated dynamic orchestrator instruction for {user_email} "
                            f"({access_level} access, allowed_agents: {allowed_agents})"
                        )

            # If user doesn't have full access, restrict available sub-agents
            if allowed_agents != "all":
                # Only allow orchestrator access for users with limited access
                # The authorization callback will block transfers to non-read-only agents
                if agent_name and agent_name != settings.ORCHESTRATOR_AGENT_NAME:
                    # This is a sub-agent - check if user has access
                    auth_agent_name = settings.AGENT_NAME_MAP.get(
                        agent_name, agent_name
                    )

                    if (
                        isinstance(allowed_agents, list)
                        and auth_agent_name not in allowed_agents
                    ):
                        logger.warning(
                            f"[Auth] User {user_email} attempted to access unauthorized agent "
                            f"'{auth_agent_name}' (has {access_level} access, allowed: {allowed_agents})"
                        )
                        raise AgentAuthorizationError(
                            f"Access denied: You have {access_level} access and can only use these agents: "
                            f"{', '.join(allowed_agents)}. The agent '{auth_agent_name}' requires write access."
                        )

        auth_instructions = _get_authorization_instructions(
            allowed_agents, access_level
        )

        # Modify the LLM request's system instruction to include authorization restrictions
        if auth_instructions and llm_request and hasattr(llm_request, "config"):
            if hasattr(llm_request.config, "system_instruction"):
                # Prepend authorization instructions to the existing system instruction
                original_instruction = llm_request.config.system_instruction or ""
                llm_request.config.system_instruction = (
                    auth_instructions + "\n\n" + original_instruction
                )
                logger.info(
                    f"Injected authorization instructions for {access_level} access user "
                    f"(allowed_agents: {allowed_agents})"
                )


def _load_orchestrator_sub_agents() -> list:
    """Return specialist stubs; real agents import on first transfer."""
    return build_stub_sub_agents(_ORCHESTRATOR_LLM)


_orchestrator_thinking_budget = (
    settings.THINKING_BUDGET_TOKENS
    if settings.THINKING_MODE_ENABLED
    and settings.THINKING_ANTHROPIC_ORCHESTRATOR_ENABLED
    else None
)

_ORCHESTRATOR_LLM = switchable_anthropic_agent_model_config(
    model=settings.SLACK_ORCHESTRATOR_LLM_MODEL,
    temperature=settings.WEB_QUALITY_AUTOMATION_ENGINEER_TEMPERATURE,
    extra_headers=settings.WEB_QUALITY_AUTOMATION_ENGINEER_EXTRA_HEADERS,
    thinking_budget_tokens=_orchestrator_thinking_budget,
    max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
).build()

_ORCHESTRATOR_SUB_AGENTS = _load_orchestrator_sub_agents()


def _restore_orchestrator_agent_catalog(agent: object) -> None:
    """Reset orchestrator sub-agents and instruction after a prior limited-access turn.

    The root orchestrator is a process-wide singleton.  A previous participant in
    the same Slack thread (or any earlier request in this worker) may have narrowed
    ``_sub_agents`` and ``_instruction`` for access_request/read users.  Write
    users with full agent access must always start from the canonical catalog.
    """
    if isinstance(agent, Agent):
        set_agent_sub_agents(
            agent,
            [
                clone_specialist(child, agent)
                for child in build_stub_sub_agents(_ORCHESTRATOR_LLM)
            ],
        )
    elif hasattr(agent, "_sub_agents"):
        agent._sub_agents = list(_ORCHESTRATOR_SUB_AGENTS)
    if hasattr(agent, "_instruction"):
        agent._instruction = AGENT_INSTRUCTION
    if hasattr(agent, "instruction"):
        agent.instruction = AGENT_INSTRUCTION
    if hasattr(agent, "_config") and hasattr(agent._config, "instruction"):
        agent._config.instruction = AGENT_INSTRUCTION


def clone_orchestrator_for_run() -> object:
    """Copy the orchestrator so auth filtering cannot race on the singleton."""
    return clone_orchestrator(
        root_agent, build_stub_sub_agents(_ORCHESTRATOR_LLM), AGENT_INSTRUCTION
    )


def _transfer_target_name(tool: object, args: dict | None) -> str | None:
    name = getattr(tool, "name", "") or ""
    if name != "transfer_to_agent":
        return None
    target = (args or {}).get("agent_name")
    return str(target) if target else None


async def _materialize_transfer_target(
    tool: object,
    args: dict,
    tool_context: object,
) -> None:
    """Import the real specialist before ADK hands off to a stub."""
    target = _transfer_target_name(tool, args)
    if not target:
        return None
    invocation = getattr(tool_context, "_invocation_context", None)
    parent = getattr(invocation, "agent", None) if invocation else None
    if parent is None:
        parent = getattr(tool_context, "agent", None)
    if parent is None:
        return None
    if target not in known_specialist_names():
        return None
    try:
        replace_stub_with_real(parent, target, _ORCHESTRATOR_SUB_AGENTS)
    except KeyError:
        logger.warning("orchestrator_unknown_transfer_target", agent_name=target)
    return None


async def _materialize_from_llm_response(
    callback_context: CallbackContext,
    llm_response: object,
) -> None:
    """Cover transfer_to_agent when ADK emits it as a function call, not a tool wrap."""
    content = getattr(llm_response, "content", None)
    parts = getattr(content, "parts", None) or []
    agent = callback_agent(callback_context)
    if agent is None:
        return None
    for part in parts:
        fc = getattr(part, "function_call", None)
        if not fc or getattr(fc, "name", None) != "transfer_to_agent":
            continue
        args = getattr(fc, "args", None) or {}
        target = args.get("agent_name")
        if not target:
            continue
        try:
            replace_stub_with_real(agent, str(target), _ORCHESTRATOR_SUB_AGENTS)
        except KeyError:
            logger.warning("orchestrator_unknown_transfer_target", agent_name=target)
    return None


# Shared Slack toolkit.
# Phase 2 tools need OAuth scopes the deployed app may not have yet — they are
# registered only once SLACK_EXTENDED_SCOPES_ENABLED confirms the scope rollout.
_slack_toolkit_tools = list(PHASE1_TOOLS)
if settings.SLACK_EXTENDED_SCOPES_ENABLED:
    _slack_toolkit_tools += PHASE2_TOOLS

_orchestrator_tools: list[object] = [
    fetch_clickup_task_description,
    fetch_slack_thread,
    get_current_date,
    list_cron_jobs,
    search_cron_jobs,
    get_cron_job,
    run_cron_job,
    create_cron_job,
    update_cron_job,
    delete_cron_job,
    generate_and_send_chart,
    generate_and_send_card,
    read_staged_file,
    get_pdf_image,
    post_file_to_slack,
    design_and_publish_html,
    create_conductor_access_request,
    search_agent_capabilities,
    _slack_research_agent_tool(),
    *_slack_toolkit_tools,
]
if settings.DYNAMIC_WORKFLOWS_ENABLED:
    _orchestrator_tools.append(run_dynamic_agent_workflow)


def _chain_before_tool(base_handler, extra_handler):
    """Run *extra_handler* then *base_handler* for before_tool_callback."""

    async def chained(tool, args, tool_context):  # noqa: ANN001
        extra = extra_handler(tool, args, tool_context)
        if inspect.isawaitable(extra):
            await extra
        result = base_handler(tool, args, tool_context)
        if inspect.isawaitable(result):
            return await result
        return result

    return chained


root_agent = Agent(
    name=AGENT_NAME,
    model=_ORCHESTRATOR_LLM,
    description=AGENT_DESCRIPTION,
    instruction=AGENT_INSTRUCTION,
    tools=inject_memory_tools(_orchestrator_tools),
    sub_agents=_ORCHESTRATOR_SUB_AGENTS,
    before_tool_callback=make_access_request_tool_gate(
        _chain_before_tool(handle_mcp_errors, _materialize_transfer_target)
    ),
    before_agent_callback=wrap_memory_before_agent_callback(None),
    before_model_callback=[
        combined_before_model_callback,
        auto_inject_memories,
        load_artifact_references,
    ],
    after_model_callback=chain_after_model_callbacks(
        _materialize_from_llm_response,
        track_llm_turn_cost_after_model,
    ),
    after_agent_callback=wrap_memory_after_agent_callback(None),
)

logger.info("slack_orchestrator_agent_initialized_successfully")
logger.info("authorization_callback_registered_agent_access_will_be_valid")
