"""Shared Datadog MCP toolset wiring for all agents in this repo.

Environment terminology
-----------------------
* **Core DataDog** — the primary Datadog org (``CORE_DATADOG_*`` settings).

This module provides a single, reusable factory for building Datadog MCP
toolsets. Two named builders are exported:

* :func:`build_core_datadog_mcp_toolset` — targets the **Core** Datadog
  org (``CORE_DATADOG_*`` settings); used by the system analysis / incident
  analyst agents.
* :func:`build_core_incident_analyst_datadog_mcp_toolset` — also targets the
  **Core** Datadog org but scopes every query to the services defined in
  ``CORE_INCIDENT_ANALYST_DATADOG_SERVICES`` and exposes the extended tool set
  (logs, events, metrics, monitors); used by the default incident analyst.

Both builders delegate to the shared :func:`_build_datadog_mcp_toolset`
helper so all logic — credential validation, connection params, fingerprinting,
and error handling — lives in exactly one place.

Design constraints
------------------
* Datadog authenticates with long-lived API + application keys; no token
  rotation is needed, so ``StreamableHTTPConnectionParams`` covers the
  transport layer on its own.
* The toolset is :class:`RetryingSanitizedMCPToolSet` rather than the vanilla
  ADK ``McpToolset``: agents backed by Anthropic Claude via LiteLLM need
  JSON Schema draft 2020-12-compliant ``input_schema`` fields. ADK's Gemini
  proto round-trip leaks uppercase type names (``STRING``) and snake_case
  keywords (``any_of``) into nested schemas, which causes Anthropic to 400 the
  entire turn on the first non-conformant Datadog tool. See
  :mod:`src.tools.sanitized_mcp` for the full background.

Security contract
-----------------
* API and application keys are **only** placed inside the
  ``StreamableHTTPConnectionParams.headers`` dict. They are never logged,
  never returned, and never embedded in argv (there is no subprocess).
* On successful init a sha256[:8] fingerprint of each key is logged so
  operators can correlate rotations without seeing the raw credential.
* Each builder fails closed: any misconfiguration — missing API/APP keys,
  keys set but URL unset, etc. — is logged at startup and the builder returns
  ``None`` so the agent continues to boot with its other tools. Datadog is an
  optional integration; it must never take the agent down with it.
"""

from __future__ import annotations

import copy
import hashlib
from typing import Any, override
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from google.adk.tools import FunctionTool
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.mcp_tool.mcp_session_manager import (
    StreamableHTTPConnectionParams,
)

from src.config.settings import settings
from src.logging import get_logger
from src.tools.datadog_compaction import (
    DEFAULT_LOG_TOP_K,
    DEFAULT_METRIC_MAX_POINTS,
    compact_dashboard_response,
    compact_datadog_response,
    compact_widget_response,
)
from src.tools.datadog_dashboard_tool import make_get_dashboard_widget
from src.tools.sanitized_mcp import RetryingSanitizedMCPToolSet

logger = get_logger(__name__)

# MCP server tools fetched at runtime.  ``get_widget`` is loaded internally only;
# agents receive ``get_dashboard_widget`` (composite) instead.
_DATADOG_MCP_INTERNAL_TOOL_FILTER = [
    # Observability tools (core toolset)
    "search_datadog_logs",
    "search_datadog_events",
    "get_datadog_metric",
    "search_datadog_monitors",
    # Dashboard tools (core + dashboards toolsets)
    "search_datadog_dashboards",
    "get_datadog_dashboard",
    # Internal widget tool (widgets toolset — requires toolsets=widgets in MCP URL)
    "get_widget",
]

# Backward-compatible alias used by tests and custom tool_filter overrides.
_DATADOG_MCP_TOOL_FILTER = _DATADOG_MCP_INTERNAL_TOOL_FILTER

_INTERNAL_GET_WIDGET_TOOL = "get_widget"
_AGENT_GET_DASHBOARD_WIDGET_TOOL = "get_dashboard_widget"

# MCP URL toolsets required for dashboard index + live widget data tools.
_DASHBOARD_WIDGET_MCP_TOOLSETS = ("dashboards", "widgets")


def _needs_dashboard_widget_toolsets(tool_filter: list[str]) -> bool:
    """Return True when the allowlist expects dashboard or widget MCP tools."""
    dashboard_tools = {
        "search_datadog_dashboards",
        "get_datadog_dashboard",
        _INTERNAL_GET_WIDGET_TOOL,
        _AGENT_GET_DASHBOARD_WIDGET_TOOL,
    }
    return bool(dashboard_tools.intersection(tool_filter))


def ensure_dashboard_widget_mcp_url(mcp_url: str) -> str:
    """Ensure the MCP URL exposes ``dashboards`` and ``widgets`` toolsets.

    The composite ``get_dashboard_widget`` tool depends on the internal MCP
    ``get_widget`` tool, which is only published when ``toolsets=widgets`` is
    present in the URL query string.
    """
    parsed = urlparse(mcp_url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    toolsets = [
        part.strip()
        for part in query.get("toolsets", [""])[0].split(",")
        if part.strip()
    ]
    changed = False
    for required in _DASHBOARD_WIDGET_MCP_TOOLSETS:
        if required not in toolsets:
            toolsets.append(required)
            changed = True
    if not changed:
        return mcp_url
    query["toolsets"] = [",".join(toolsets)]
    return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))


def agent_facing_datadog_tool_names(mcp_tool_filter: list[str]) -> list[str]:
    """Map the MCP allowlist to the tool names exposed to agents."""
    return [
        _AGENT_GET_DASHBOARD_WIDGET_TOOL if name == _INTERNAL_GET_WIDGET_TOOL else name
        for name in mcp_tool_filter
    ]


def _resolve_mcp_tool_name(tool: BaseTool) -> str:
    """Return the MCP tool name for *tool* (handles McpTool wrappers)."""
    name = getattr(tool, "name", None)
    if isinstance(name, str) and name:
        return name
    mcp_tool = getattr(tool, "_mcp_tool", None)
    mcp_name = getattr(mcp_tool, "name", None)
    if isinstance(mcp_name, str) and mcp_name:
        return mcp_name
    return "unknown"


class DatadogSanitizedMCPToolset(RetryingSanitizedMCPToolSet):
    """RetryingSanitizedMCPToolSet with a hard query-length limit and optional service filter.

    Enforces ``settings.DATADOG_QUERY_MAX_LENGTH`` at two complementary layers:

    1. **Schema layer** (``_resolve_input_schema``): injects ``maxLength`` on
       the ``query`` property of every Datadog tool's input schema so the LLM
       sees the constraint before it ever constructs a query string.

    2. **Runtime layer** (``get_tools``): wraps each tool's ``run_async`` in an
       async guard that returns an error string to the agent — without
       forwarding the call to the MCP server — when the ``query`` argument
       exceeds the limit.

    When ``required_service_filter`` is set, every query is automatically
    scoped to that service (e.g. ``"service:orders-api"``) before being
    forwarded. If the filter is already present in the query it is not
    duplicated.

    When ``compact_for_health`` is ``True``, the raw MCP response for
    ``get_datadog_metric``, ``search_datadog_logs``, and
    ``search_datadog_monitors`` is post-processed by
    :func:`~src.tools.datadog_compaction.compact_datadog_response` before
    being returned to the agent.  This reduces large time-series and full log
    payloads to the statistical aggregates that health-analysis skills
    (``*-health``) actually need, cutting LLM context size significantly.
    ``search_datadog_events`` is never compacted (it is not used in health
    skills and may be needed raw for incident investigation).

    ``log_top_k`` controls how many error-signature groups the log compactor
    returns (default: :data:`~src.tools.datadog_compaction.DEFAULT_LOG_TOP_K`).
    Only used when ``compact_for_health`` is ``True``.

    ``compact_logs`` controls whether ``search_datadog_logs`` responses are
    compacted.  Set it to ``False`` to leave logs raw (full lines, trace IDs)
    while still compacting metrics and monitors — useful when a single toolset
    is shared between health analysis and incident investigation and the
    incident path needs full log fidelity.  Only used when
    ``compact_for_health`` is ``True``.

    ``metric_max_points`` controls how many raw metric data points are retained
    per series.  ``0`` (default) keeps only the statistical aggregates; a
    positive value also returns a downsampled ``pointlist`` (first, last, and
    peak always retained) so the agent can inspect the actual series shape.
    Only used when ``compact_for_health`` is ``True``.
    """

    def __init__(
        self,
        *args: Any,
        required_service_filter: str | None = None,
        compact_for_health: bool = False,
        log_top_k: int = DEFAULT_LOG_TOP_K,
        compact_logs: bool = True,
        metric_max_points: int = DEFAULT_METRIC_MAX_POINTS,
        dashboard_api_key: str = "",
        dashboard_app_key: str = "",
        resolved_tool_filter: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._resolved_tool_filter = (
            resolved_tool_filter or _DATADOG_MCP_INTERNAL_TOOL_FILTER
        )
        self._required_service_filter = required_service_filter
        self._compact_for_health = compact_for_health
        self._log_top_k = log_top_k
        self._compact_logs = compact_logs
        self._metric_max_points = metric_max_points
        self._dashboard_api_key = dashboard_api_key
        self._dashboard_app_key = dashboard_app_key

    def _resolve_input_schema(self, tool: BaseTool) -> dict[str, Any] | None:
        raw_schema = super()._resolve_input_schema(tool)
        if raw_schema is None:
            return None

        schema = copy.deepcopy(raw_schema)
        properties = schema.get("properties") or {}
        if "query" in properties:
            properties["query"].setdefault(
                "maxLength", settings.DATADOG_QUERY_MAX_LENGTH
            )

        return schema

    @override
    async def get_tools(
        self,
        readonly_context: Any | None = None,
    ) -> list[BaseTool]:
        tools = await super().get_tools(readonly_context)
        agent_tools: list[BaseTool] = []
        get_widget_run_async: Any | None = None

        for tool in tools:
            original_run = tool.run_async
            tool_name = _resolve_mcp_tool_name(tool)

            async def _guarded_run(
                *,
                args: dict[str, Any],
                tool_context: Any,
                _orig=original_run,
                _tool_name: str = tool_name,
                _sf: str | None = self._required_service_filter,
                _compact: bool = self._compact_for_health,
                _top_k: int = self._log_top_k,
                _compact_logs: bool = self._compact_logs,
                _metric_max_points: int = self._metric_max_points,
            ) -> Any:
                # Only apply the service-filter injection and length guard when
                # the tool call actually includes a "query" argument.  Tools
                # like get_datadog_metric use "metric_name" instead, and
                # injecting a phantom "query" key would corrupt their call.
                if "query" in args:
                    query: str = args["query"]
                    if _sf and _sf not in query:
                        query = f"{_sf} {query}".strip()
                        args = {**args, "query": query}
                    max_len = settings.DATADOG_QUERY_MAX_LENGTH
                    if len(query) > max_len:
                        logger.warning(
                            "Datadog tool '%s' called with query length %d, "
                            "which exceeds the %d-character limit; rejecting.",
                            _tool_name,
                            len(query),
                            max_len,
                        )
                        return (
                            f"Error: the query is {len(query)} characters long, "
                            f"which exceeds the {max_len}-character limit "
                            f"enforced by Datadog's search API. "
                            f"Please shorten the query and try again."
                        )
                result = await _orig(args=args, tool_context=tool_context)
                # Dashboard definitions are always compacted regardless of the
                # compact_for_health flag — raw payloads exceed 300K tokens.
                if _tool_name == "get_datadog_dashboard":
                    result = compact_dashboard_response(result)
                elif _tool_name == "get_widget":
                    result = compact_widget_response(result)
                elif _compact:
                    result = compact_datadog_response(
                        _tool_name,
                        result,
                        top_k=_top_k,
                        compact_logs=_compact_logs,
                        metric_max_points=_metric_max_points,
                    )
                return result

            tool.run_async = _guarded_run  # type: ignore[method-assign]

            if tool_name == _INTERNAL_GET_WIDGET_TOOL:
                # Keep get_widget internal — agents use get_dashboard_widget instead.
                get_widget_run_async = _guarded_run
            else:
                agent_tools.append(tool)

        if get_widget_run_async is not None:
            composite = make_get_dashboard_widget(
                get_widget_run_async=get_widget_run_async,
                api_key=self._dashboard_api_key,
                app_key=self._dashboard_app_key,
            )
            agent_tools.append(FunctionTool(func=composite))
        elif _INTERNAL_GET_WIDGET_TOOL in self._resolved_tool_filter:
            logger.warning(
                "Datadog MCP did not expose internal '%s'; '%s' is unavailable to agents. "
                "Ensure the MCP URL includes toolsets=widgets (and dashboards). "
                "Agents will fall back to hand-crafted get_datadog_metric queries.",
                _INTERNAL_GET_WIDGET_TOOL,
                _AGENT_GET_DASHBOARD_WIDGET_TOOL,
            )

        logger.debug(
            "datadog_mcp_agent_tools_registered",
            tool_names=[getattr(t, "name", type(t).__name__) for t in agent_tools],
        )
        return agent_tools


def _fingerprint(secret: str) -> str:
    """Return a short, non-reversible tag for log correlation.

    sha256 is used only as a collision-resistant identity hash here — not for
    confidentiality. The prefix length (8 hex chars) is short enough that the
    raw secret cannot be recovered from logs, yet long enough to distinguish
    rotations in practice.
    """
    return hashlib.sha256(secret.encode()).hexdigest()[:8]


def _build_datadog_mcp_toolset(
    *,
    org_label: str,
    api_key: str | None,
    app_key: str | None,
    api_key_env: str,
    app_key_env: str,
    mcp_url: str | None,
    mcp_url_env: str,
    timeout: float,
    sse_read_timeout: float,
    max_retries: int,
    tool_filter: list[str] | None = None,
    required_service_filter: str | None = None,
    compact_for_health: bool = False,
    log_top_k: int = DEFAULT_LOG_TOP_K,
    compact_logs: bool = True,
    metric_max_points: int = DEFAULT_METRIC_MAX_POINTS,
) -> DatadogSanitizedMCPToolset | None:
    """Shared builder — construct a Datadog MCP toolset or return None.

    Args:
        org_label: Human-readable org name used in log messages (e.g. "Core").
        api_key: Value of the Datadog API key setting.
        app_key: Value of the Datadog application key setting.
        api_key_env: Env-var name for the API key (used in warning messages).
        app_key_env: Env-var name for the application key.
        mcp_url: Base URL of the Datadog MCP server.
        mcp_url_env: Env-var name for the MCP URL (used in warning messages).
        timeout: HTTP connection timeout in seconds.
        sse_read_timeout: SSE read timeout in seconds.
        max_retries: Number of retry attempts on transient failures.
        tool_filter: Explicit allowlist of MCP tool names to expose.  When
            ``None`` (default) ``_DATADOG_MCP_TOOL_FILTER`` is used.
        required_service_filter: When set (e.g. ``"service:orders-api"`` or a
            compound ``"(service:A OR service:B)"``), every query is
            automatically scoped to that filter if not already present.
            ``None`` means no enforcement (default, all orgs/agents).
        compact_for_health: When ``True``, wrap each tool's ``run_async`` to
            post-process responses through
            :func:`~src.tools.datadog_compaction.compact_datadog_response`,
            reducing large raw payloads to the statistical aggregates needed
            by health-analysis skills.  Defaults to ``False`` so incident
            investigation paths are unaffected.
        log_top_k: Maximum number of error-signature groups returned by the
            log compactor when ``compact_for_health`` is ``True``.  Defaults
            to :data:`~src.tools.datadog_compaction.DEFAULT_LOG_TOP_K` (10).
            Pass a higher value (e.g. 20) for agents that need broader log
            coverage.
        compact_logs: When ``False``, leave ``search_datadog_logs`` responses
            raw while still compacting metrics and monitors.  Only meaningful
            when ``compact_for_health`` is ``True``.  Defaults to ``True``.
        metric_max_points: Cap on raw metric data points retained per series.
            ``0`` (default) keeps aggregates only; a positive value also
            returns a downsampled ``pointlist``.  Only meaningful when
            ``compact_for_health`` is ``True``.

    Returns:
        A configured :class:`RetryingSanitizedMCPToolSet`, or ``None`` when
        credentials or the URL are absent/invalid.

    """
    if not api_key or not app_key:
        logger.warning(
            "%s Datadog MCP credentials are not configured (%s / %s); "
            "Datadog MCP tools will be unavailable.",
            org_label,
            api_key_env,
            app_key_env,
        )
        return None

    if not mcp_url:
        logger.warning(
            "%s Datadog MCP misconfigured: %s and %s are set but %s is not; "
            "Datadog MCP tools will be unavailable.",
            org_label,
            api_key_env,
            app_key_env,
            mcp_url_env,
        )
        return None

    resolved_tool_filter = (
        tool_filter if tool_filter is not None else _DATADOG_MCP_INTERNAL_TOOL_FILTER
    )
    agent_tool_names = agent_facing_datadog_tool_names(resolved_tool_filter)

    resolved_mcp_url = mcp_url
    if _needs_dashboard_widget_toolsets(resolved_tool_filter):
        resolved_mcp_url = ensure_dashboard_widget_mcp_url(mcp_url)
        if resolved_mcp_url != mcp_url:
            logger.info(
                "%s Datadog MCP URL augmented with dashboards/widgets toolsets.",
                org_label,
            )

    connection_params = StreamableHTTPConnectionParams(
        url=resolved_mcp_url,
        headers={
            "DD_API_KEY": api_key,
            "DD_APPLICATION_KEY": app_key,
        },
        timeout=timeout,
        sse_read_timeout=sse_read_timeout,
    )

    logger.info(
        "%s Datadog MCP toolset initialised (api_key_fp=%s, app_key_fp=%s, tools=%s).",
        org_label,
        _fingerprint(api_key),
        _fingerprint(app_key),
        agent_tool_names,
    )

    return DatadogSanitizedMCPToolset(
        connection_params=connection_params,
        tool_filter=resolved_tool_filter,
        max_retries=max_retries,
        required_service_filter=required_service_filter,
        compact_for_health=compact_for_health,
        log_top_k=log_top_k,
        compact_logs=compact_logs,
        metric_max_points=metric_max_points,
        dashboard_api_key=api_key,
        dashboard_app_key=app_key,
        resolved_tool_filter=resolved_tool_filter,
    )


def build_core_datadog_mcp_toolset(
    required_service_filter: str | None = None,
    compact_for_health: bool = False,
    log_top_k: int = DEFAULT_LOG_TOP_K,
    compact_logs: bool = True,
    metric_max_points: int = DEFAULT_METRIC_MAX_POINTS,
) -> DatadogSanitizedMCPToolset | None:
    """Return the Core Datadog MCP toolset, or None if unconfigured.

    Targets the **Core DataDog** environment via ``CORE_DATADOG_*`` settings.
    Used by the system analysis / incident analyst agents.

    Reads ``CORE_DATADOG_API_KEY``, ``CORE_DATADOG_APPLICATION_KEY``, and
    ``CORE_DATADOG_MCP_URL`` from settings. Both keys must be present; if the
    URL is missing a warning is logged and ``None`` is returned so the agent
    continues to boot with its other tools.

    Args:
        required_service_filter: When set, every query is automatically scoped
            to this service (e.g. a configured service tag).
            ``None`` means no enforcement (default).
        compact_for_health: When ``True``, post-process tool responses to
            statistical aggregates suitable for health-analysis skills.
            Defaults to ``False`` so incident investigation is unaffected.
        log_top_k: Maximum error-signature groups returned by the log
            compactor when ``compact_for_health`` is ``True``.
            Defaults to :data:`~src.tools.datadog_compaction.DEFAULT_LOG_TOP_K`.
        compact_logs: When ``False``, leave logs raw while still compacting
            metrics and monitors.  Only meaningful when ``compact_for_health``
            is ``True``.  Defaults to ``True``.
        metric_max_points: Cap on raw metric data points retained per series.
            ``0`` (default) keeps aggregates only; a positive value also
            returns a downsampled ``pointlist``.  Only meaningful when
            ``compact_for_health`` is ``True``.

    """
    return _build_datadog_mcp_toolset(
        org_label="Core",
        api_key=settings.CORE_DATADOG_API_KEY,
        app_key=settings.CORE_DATADOG_APPLICATION_KEY,
        api_key_env="CORE_DATADOG_API_KEY",
        app_key_env="CORE_DATADOG_APPLICATION_KEY",
        mcp_url=settings.CORE_DATADOG_MCP_URL,
        mcp_url_env="CORE_DATADOG_MCP_URL",
        timeout=settings.CORE_DATADOG_MCP_TIMEOUT,
        sse_read_timeout=settings.CORE_DATADOG_MCP_SSE_READ_TIMEOUT,
        max_retries=settings.CORE_DATADOG_MCP_MAX_RETRIES,
        required_service_filter=required_service_filter,
        compact_for_health=compact_for_health,
        log_top_k=log_top_k,
        compact_logs=compact_logs,
        metric_max_points=metric_max_points,
    )


def build_core_incident_analyst_datadog_mcp_toolset(
    compact_for_health: bool = False,
    log_top_k: int = DEFAULT_LOG_TOP_K,
    compact_logs: bool = True,
    metric_max_points: int = DEFAULT_METRIC_MAX_POINTS,
) -> DatadogSanitizedMCPToolset | None:
    """Return the Core Datadog MCP toolset for the default incident analyst.

    Targets the **Core DataDog** environment. Use this builder **only** for
    the default incident analyst. All other incident analysts should use
    :func:`build_core_datadog_mcp_toolset` with an explicit ``required_service_filter``.

    Reads credentials from the shared ``CORE_DATADOG_*`` settings and scopes
    every query to the services listed in
    ``CORE_INCIDENT_ANALYST_DATADOG_SERVICES``.  When multiple services are
    configured they are combined into a compound OR filter at runtime, e.g.
    ``(service:A OR service:B)``, so logs/events from all relevant runtime
    environments are reachable.

    Exposes eight tools: ``search_datadog_logs``, ``search_datadog_events``,
    ``get_datadog_metric``, ``search_datadog_monitors``,
    ``search_datadog_dashboards``, ``get_datadog_dashboard``, and
    ``get_dashboard_widget`` (composite — resolves widget definition
    server-side; raw ``get_widget`` is not agent-facing).

    Returns ``None`` (agent continues to boot) when credentials are absent or
    the MCP URL is not set.

    Args:
        compact_for_health: When ``True``, post-process tool responses to
            statistical aggregates suitable for health-analysis skills.
            Defaults to ``False`` so incident investigation is unaffected.
        log_top_k: Maximum error-signature groups returned by the log
            compactor when ``compact_for_health`` is ``True``.
            Defaults to :data:`~src.tools.datadog_compaction.DEFAULT_LOG_TOP_K`.
        compact_logs: When ``False``, leave logs raw while still compacting
            metrics and monitors.  Only meaningful when ``compact_for_health``
            is ``True``.  Defaults to ``True``.
        metric_max_points: Cap on raw metric data points retained per series.
            ``0`` (default) keeps aggregates only; a positive value also
            returns a downsampled ``pointlist``.  Only meaningful when
            ``compact_for_health`` is ``True``.

    """
    raw_services = settings.CORE_INCIDENT_ANALYST_DATADOG_SERVICES.strip()
    services = [s.strip() for s in raw_services.split(",") if s.strip()]
    if len(services) == 1:
        service_filter: str | None = services[0]
    elif services:
        service_filter = f"({' OR '.join(services)})"
    else:
        service_filter = None

    return _build_datadog_mcp_toolset(
        org_label="Core (incident analyst)",
        api_key=settings.CORE_DATADOG_API_KEY,
        app_key=settings.CORE_DATADOG_APPLICATION_KEY,
        api_key_env="CORE_DATADOG_API_KEY",
        app_key_env="CORE_DATADOG_APPLICATION_KEY",
        mcp_url=settings.CORE_DATADOG_MCP_URL,
        mcp_url_env="CORE_DATADOG_MCP_URL",
        timeout=settings.CORE_DATADOG_MCP_TIMEOUT,
        sse_read_timeout=settings.CORE_DATADOG_MCP_SSE_READ_TIMEOUT,
        max_retries=settings.CORE_DATADOG_MCP_MAX_RETRIES,
        required_service_filter=service_filter,
        compact_for_health=compact_for_health,
        log_top_k=log_top_k,
        compact_logs=compact_logs,
        metric_max_points=metric_max_points,
    )
