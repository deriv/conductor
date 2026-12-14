"""Tool manager for the incident investigation agent and its sub-agents."""

import pathlib

from src.logging import get_logger
from src.tools.bundles import (
    agent_utilities_bundle,
    combine_tool_bundles,
    filesystem_readonly_bundle,
)

logger = get_logger(__name__)

_SKILLS_DIR = pathlib.Path(__file__).resolve().parent.parent / "skills"
_SHARED_SKILLS_DIR = (
    pathlib.Path(__file__).resolve().parent.parent.parent / "src" / "agents" / "skills"
)

# Loaded from src/agents/skills/ for every system analyst agent.
_SHARED_SKILL_NAMES = [
    "datadog-query-guide",
    "service-dependency-guide",
    "datadog-dashboard-guide",
]


def _build_core_kb_bundle() -> list:
    """Build and return the code KB tools backed by ``CORE_INCIDENT_KB_SUPABASE_TABLE``.

    Creates one ``SupabaseIncidentKBStorage`` per configured branch with
    ``domain="core"`` and returns the four KB query tools bound to those
    storage instances.  Construction is deferred to agent startup so
    Supabase credentials are available from the environment.
    """
    from ..config.settings import settings
    from ..storage import SupabaseIncidentKBStorage
    from .kb_tools import build_kb_tools

    branches = [
        b.strip() for b in settings.CORE_INCIDENT_KB_BRANCHES.split(",") if b.strip()
    ]
    if not branches:
        logger.info("incident_kb_skipped_no_branches_configured", domain="core")
        return []
    storages = [
        SupabaseIncidentKBStorage(
            domain="core",
            branch=branch,
            table=settings.CORE_INCIDENT_KB_SUPABASE_TABLE,
        )
        for branch in branches
    ]
    logger.info(
        "incident_kb_storages_created",
        domain="core",
        branches=branches,
        table=settings.CORE_INCIDENT_KB_SUPABASE_TABLE,
    )
    return build_kb_tools(storages)


def _parse_tools_csv(raw: str | None) -> list[str] | None:
    """Parse a comma-separated tool list into a strict client-side allowlist.

    Returns ``None`` when the setting is blank, which means the corresponding
    PostHog MCP version is skipped entirely (no point opening a session that
    exposes nothing).
    """
    if not raw:
        return None
    names = [name.strip() for name in raw.split(",") if name.strip()]
    return names or None


def _build_posthog_bundles() -> list:
    """Build the PostHog MCP toolset bundle (v2 only).

    The system analysis specialists only need the v2 SQL-first surface
    (``query-*`` wrappers + ``execute-sql`` / ``read-data-schema``) driven by
    ``POSTHOG_MCP_V2_TOOLS``.  Skipping v1 avoids a second MCP session per
    specialist.  The toolset is wrapped in its own single-element bundle so it
    composes cleanly with :func:`combine_tool_bundles`.  Returns an empty list
    when the v2 allowlist is blank or ``POSTHOG_API_KEY`` is not configured so
    the agent still boots.
    """
    from src.tools.posthog_mcp import build_posthog_mcp_toolset  # noqa: PLC0415, I001

    from ..config.settings import settings  # noqa: PLC0415

    tool_filter = _parse_tools_csv(settings.POSTHOG_MCP_V2_TOOLS)
    if tool_filter is None:
        return []
    toolset = build_posthog_mcp_toolset(tool_filter=tool_filter, version=2)
    if toolset is None:
        return []
    return [[toolset]]


def get_agent_tools(  # noqa: PLR0913
    include_core_kb: bool = False,
    include_datadog: bool = False,
    datadog_service_filter: str | None = None,
    include_service_dependency_graph: bool = False,
    include_incident_io: bool = False,
    include_posthog: bool = False,
    local_skill_names: tuple[str, ...] = (),
) -> list:
    """Return the tool set for an incident analysis sub-agent.

    All leaf agents share the same base tools (read-only filesystem,
    agent utilities, and the shared skill toolset).  Optional capabilities
    are enabled per-agent via ``include_*`` flags:

    * ``include_core_kb`` — adds four code knowledge-base query tools
      (``core_kb_search``, ``core_kb_list_workflows``, ``core_kb_get_file``,
      ``core_kb_stats``) backed by ``CORE_INCIDENT_KB_SUPABASE_TABLE``.
    * ``include_datadog`` — adds the Datadog MCP toolset
      (search_datadog_logs, search_datadog_events, get_datadog_metric,
      search_datadog_monitors).  When ``datadog_service_filter`` is provided the
      toolset is scoped to that specific service; otherwise the compound filter
      from ``CORE_INCIDENT_ANALYST_DATADOG_SERVICES`` is used.
    * ``include_service_dependency_graph`` — adds four service dependency
      graph tools (``service_dependency_find``,
      ``service_dependency_get_dependencies``,
      ``service_dependency_get_dependents``, ``service_dependency_stats``)
      backed by the ``service_dependency_edges`` table.
    * ``include_incident_io`` — adds the incident.io MCP toolset via
      :func:`src.tools.incident_io_mcp.build_incident_io_mcp_toolset`.
      Silently omitted when ``INCIDENT_IO_API_KEY`` is not configured.
    * ``include_posthog`` — adds the PostHog MCP toolset (v2 only) via
      :func:`src.tools.posthog_mcp.build_posthog_mcp_toolset`.  The tool
      allowlist comes from ``POSTHOG_MCP_V2_TOOLS``.  Silently omitted when
      ``POSTHOG_API_KEY`` is not configured.
    * ``local_skill_names`` — loads named skills from the
      ``system_analysis_agent/skills/`` directory into a single
      ``SkillToolset`` prepended to the tool list.

    Args:
        include_core_kb: Add the code knowledge-base query tools.
        include_datadog: Add the Datadog MCP toolset.
        datadog_service_filter: ``service:<name>`` filter for the Datadog
            toolset, e.g. ``"service:your-service"``.  Overrides the default
            ``CORE_INCIDENT_ANALYST_DATADOG_SERVICES`` when set.
        include_service_dependency_graph: Add service dependency graph tools.
        include_incident_io: Add the incident.io MCP toolset.
        include_posthog: Add the PostHog MCP toolset (v2 only).
        local_skill_names: Skill subdirectory names under
            ``system_analysis_agent/skills/`` to load.

    Returns:
        list: A list of configured tools for incident analysis.

    """
    from ..config.settings import settings  # noqa: PLC0415, I001
    from src.tools.bundles import build_combined_skill_toolset  # noqa: PLC0415, I001
    from src.tools.datadog_mcp import build_core_datadog_mcp_toolset  # noqa: PLC0415, I001
    from src.tools.datadog_mcp import build_core_incident_analyst_datadog_mcp_toolset  # noqa: PLC0415, I001

    bundles: list = []

    skill_sources = [(_SHARED_SKILLS_DIR, _SHARED_SKILL_NAMES)]
    if local_skill_names:
        skill_sources.append((_SKILLS_DIR, list(local_skill_names)))
    bundles.append([build_combined_skill_toolset(*skill_sources)])

    bundles += [
        filesystem_readonly_bundle(),
        agent_utilities_bundle(),
    ]

    if include_core_kb:
        bundles.append(_build_core_kb_bundle())

    if include_service_dependency_graph:
        from ..tools.service_dependency_tools import (
            TOOLS as _svc_dep_tools,  # noqa: PLC0415
        )

        bundles.append(list(_svc_dep_tools))

    if include_datadog:
        # Compact Datadog metric + monitor responses so long-window health
        # queries (3-7 days) do not overflow the LLM context.  Metrics keep the
        # statistical aggregates PLUS a downsampled slice of the raw points
        # (metric_max_points) so the agent can still inspect the series shape.
        # Logs are left raw when SYSTEM_ANALYSIS_DATADOG_COMPACT_LOGS is False
        # because the shared toolset also serves incident investigation, which
        # needs individual log lines and trace IDs for root-causing.  All three
        # knobs are configured in src/config/settings.py.
        if datadog_service_filter:
            datadog_toolset = build_core_datadog_mcp_toolset(
                required_service_filter=datadog_service_filter,
                compact_for_health=settings.SYSTEM_ANALYSIS_DATADOG_COMPACT_FOR_HEALTH,
                compact_logs=settings.SYSTEM_ANALYSIS_DATADOG_COMPACT_LOGS,
                metric_max_points=settings.SYSTEM_ANALYSIS_DATADOG_METRIC_MAX_POINTS,
            )
        else:
            datadog_toolset = build_core_incident_analyst_datadog_mcp_toolset(
                compact_for_health=settings.SYSTEM_ANALYSIS_DATADOG_COMPACT_FOR_HEALTH,
                compact_logs=settings.SYSTEM_ANALYSIS_DATADOG_COMPACT_LOGS,
                metric_max_points=settings.SYSTEM_ANALYSIS_DATADOG_METRIC_MAX_POINTS,
            )
        if datadog_toolset is not None:
            bundles.append([datadog_toolset])

    if include_incident_io:
        from src.tools.incident_io_mcp import (
            build_incident_io_mcp_toolset,  # noqa: PLC0415
        )

        incident_io_toolset = build_incident_io_mcp_toolset()
        if incident_io_toolset is not None:
            bundles.append([incident_io_toolset])

    if include_posthog:
        bundles += _build_posthog_bundles()

    return combine_tool_bundles(*bundles)
