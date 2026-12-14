"""Factory for creating incident analysis sub-agents with configurable parameters."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from google.adk.agents import Agent

from src.agents.factory import (
    StandardAgentDefinition,
    create_standard_agent,
    switchable_anthropic_agent_model_config,
)
from src.logging import get_logger

from ..config.settings import settings
from ..prompts.load_prompt import load_system_analysis_agent_prompt
from ..tools.tool_manager import get_agent_tools

logger = get_logger(__name__)


@dataclass(slots=True)
class IncidentAnalysisAgentConfig:
    """Configuration for creating an incident analysis sub-agent."""

    prompt_file: str
    """YAML prompt filename relative to the prompts/ directory, e.g. 'traffic_system_analyst_prompt.yaml'."""

    agent_log_name: str
    """Human-readable name used in log messages, e.g. 'Database System Analyst'."""

    domain_hints: str
    """Short description of domain-specific identifiers for context-length callback,
    e.g. 'database names, table names, query IDs'."""

    include_core_kb: bool = False
    """When ``True`` the Supabase code KB query tools are added.

    Adds four code knowledge-base query tools (``core_kb_search``,
    ``core_kb_list_workflows``, ``core_kb_get_file``, ``core_kb_stats``)
    backed by the ``CORE_INCIDENT_KB_SUPABASE_TABLE`` Supabase table, which
    is populated by a sync Edge Function from the branches listed in
    ``CORE_INCIDENT_KB_BRANCHES`` of your application repo.
    """

    include_datadog: bool = False
    """When ``True`` the Core Datadog MCP toolset is added to the agent's tools.

    Exposes ``search_datadog_logs``, ``search_datadog_events``,
    ``get_datadog_metric``, and ``search_datadog_monitors``.  When
    ``datadog_service_filter`` is set the toolset is scoped to that service;
    otherwise the services configured in ``CORE_INCIDENT_ANALYST_DATADOG_SERVICES``
    are used.  Silently omitted when Datadog credentials are not configured so the
    agent still boots without the integration.
    """

    datadog_service_filter: str | None = None
    """Optional ``service:<name>`` filter injected into every Datadog query when
    ``include_datadog`` is ``True`` (e.g. ``"service:your-service"``).

    When set, overrides the default ``CORE_INCIDENT_ANALYST_DATADOG_SERVICES``
    compound filter so each agent is scoped to its own service.  When ``None``
    the shared incident-analyst services from settings are used.
    """

    include_service_dependency_graph: bool = False
    """When ``True`` the service dependency graph tools are added.

    Adds four tools backed by the ``service_dependency_edges`` Supabase table,
    which is populated by the ``sync-service-dependency-graph`` Edge Function
    syncing your service-client definitions from your service-auth
    configuration repository.
    Tools: ``service_dependency_find``, ``service_dependency_get_dependencies``,
    ``service_dependency_get_dependents``, ``service_dependency_stats``.

    Useful for tracing which services call or are called by a given service,
    and for understanding the blast radius of an auth or service outage.
    """

    include_incident_io: bool = False
    """When ``True`` the incident.io MCP toolset is added.

    Exposes ``incident_io_list_incidents``, ``incident_io_get_incident``, and
    the full set of read-only tools advertised by the hosted incident.io MCP
    server at ``INCIDENT_IO_MCP_URL``.  Authentication uses the Bearer API key
    from ``INCIDENT_IO_API_KEY``.  Silently omitted when the API key is not
    configured so the agent still boots without the integration.  Intended for
    the Incident.io Analyst sub-agent only.
    """

    include_posthog: bool = False
    """When ``True`` the PostHog MCP toolset (v2 only) is added.

    Exposes ``posthog_``-prefixed SQL-first analytics tools (``query-*``
    wrappers, ``execute-sql``, ``read-data-schema``, etc.) via
    :func:`src.tools.posthog_mcp.build_posthog_mcp_toolset`, with the tool
    allowlist from ``POSTHOG_MCP_V2_TOOLS`` (the v1 surface is not opened).
    Opt-in per specialist (set ``include_posthog=True`` in the agent config).
    Silently omitted when ``POSTHOG_API_KEY`` is not configured so the agent
    still boots.
    """

    local_skill_names: tuple[str, ...] = ()
    """Skill subdirectory names to load from ``system_analysis_agent/skills/``.

    Each name must match a subdirectory containing a valid ``SKILL.md``.
    When non-empty a single ``SkillToolset`` is prepended to the tool list so
    the built-in ``list_skills`` tool only appears once.
    """


def create_incident_analysis_agent(config: IncidentAnalysisAgentConfig) -> Agent:
    """Create an incident analysis sub-agent with the given domain configuration.

    All leaf agents share the same factory call and base tool set; only the
    prompt file, domain hints, and optional ``include_*`` flags differ.

    Args:
        config: IncidentAnalysisAgentConfig with prompt, log name, domain hints,
                and optional include_* KB / integration flags.

    Returns:
        Agent: Configured incident analysis sub-agent.

    """
    logger.info(
        "creating_incident_analysis_agent",
        agent_log_name=config.agent_log_name,
        include_core_kb=config.include_core_kb,
    )

    has_datadog = config.include_datadog

    return create_standard_agent(
        StandardAgentDefinition(
            package_dir=Path(__file__).parent.parent,
            prompt_file=config.prompt_file,
            prompt_loader=load_system_analysis_agent_prompt,
            tool_provider=lambda: get_agent_tools(
                include_core_kb=config.include_core_kb,
                include_datadog=config.include_datadog,
                datadog_service_filter=config.datadog_service_filter,
                include_service_dependency_graph=config.include_service_dependency_graph,
                include_incident_io=config.include_incident_io,
                include_posthog=config.include_posthog,
                local_skill_names=config.local_skill_names,
            ),
            model_config=switchable_anthropic_agent_model_config(
                model=settings.INCIDENT_ANALYSIS_LEAF_AGENT_MODEL,
                temperature=settings.INCIDENT_ANALYSIS_LEAF_AGENT_TEMPERATURE,
                extra_headers=settings.INCIDENT_ANALYSIS_LEAF_AGENT_EXTRA_HEADERS,
                # Anthropic requires max_tokens; use Sonnet 5 output ceiling (no env
                # cap). Applies to every leaf agent this factory produces (all
                # domain analysts wired into system_analysis_agent/agent.py) — a
                # future leaf that's intentionally read-only should get its own
                # factory entry or pass a lower max_tokens here instead.
                max_tokens=settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS,
            ),
            domain_hints=config.domain_hints,
            max_context_tokens=settings.MAX_CONTEXT_TOKENS,
            max_token_length=settings.MAX_TOKEN_LENGTH,
            initialization_message=f"Initializing {config.agent_log_name} Agent...",
            configuration_message=f"Configuring {config.agent_log_name} Agent...",
            config_logs=(
                ("Agent Model", settings.INCIDENT_ANALYSIS_LEAF_AGENT_MODEL),
                (
                    "Agent Temperature",
                    settings.INCIDENT_ANALYSIS_LEAF_AGENT_TEMPERATURE,
                ),
                (
                    "Agent Extra Headers",
                    settings.INCIDENT_ANALYSIS_LEAF_AGENT_EXTRA_HEADERS,
                ),
                ("Domain", config.agent_log_name),
            ),
            log_tool_count=True,
            success_message=f"{config.agent_log_name} Agent initialized successfully.",
            include_mermaid_usage_block=True,
            include_pdf_report_block=True,
            include_evidence_based_report_block=True,
            # Inject the mandatory dashboard 3-step workflow rule for agents that
            # have Datadog and dashboard tools available.
            include_datadog_dashboard_block=has_datadog,
            include_bigquery_tools_block=True,
            # Inject PostHog tool guidance whenever the specialist has the
            # PostHog MCP toolsets wired in.
            include_posthog_tools_block=config.include_posthog,
            # Invoked as mode='single_turn' sub-agents of the incident
            # orchestrator — they cannot call transfer_to_agent.
            include_handback_block=False,
            include_html_block=True,
            agent_kwargs={
                "mode": "single_turn",
                "disallow_transfer_to_parent": True,
                "disallow_transfer_to_peers": True,
            },
        ),
        logger=logger,
    )
