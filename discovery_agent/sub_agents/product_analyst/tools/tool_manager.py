"""Tool aggregation for the Product Analyst sub-agent.

This sub-agent is a pure read-only analytics specialist: it only exposes the
PostHog MCP toolset and no write/browser/filesystem tools. Verification and
bug filing are the responsibility of the parent ``web_quality_automation_engineer``.

PostHog ships two MCP server versions (selected via the
``x-posthog-mcp-version`` header — see PostHog's "Implementing MCP tools"
handbook). v1 exposes the legacy CRUD/list/get tools; v2 is SQL-first and
exposes query wrappers + ``execute-sql`` / ``read-data-schema`` instead of
most list/get tools. To get full coverage the sub-agent opens **both**
toolsets in parallel with disjoint tool allowlists driven by
``POSTHOG_MCP_V1_TOOLS`` and ``POSTHOG_MCP_V2_TOOLS``.

Every tool returned by the toolsets is exposed to the LLM with a
``posthog_`` prefix applied by ADK's ``BaseToolset.get_tools_with_prefix``
(see :func:`src.tools.posthog_mcp.build_posthog_mcp_toolset`). The
``POSTHOG_MCP_V*_TOOLS`` allowlists, however, continue to use the
unprefixed PostHog names because that is what the PostHog MCP server
expects in its ``tools=`` URL parameter and in its own ``ListTools``
response.
"""

from __future__ import annotations

from src.config.settings import settings
from src.logging import get_logger
from src.tools.csv_slack_tool import post_file_to_slack
from src.tools.current_date import get_current_date
from src.tools.posthog_mcp import build_posthog_mcp_toolset
from src.tools.staged_file_reader import read_staged_file
from src.tools.staged_pdf_image_reader import get_pdf_image

logger = get_logger(__name__)


def _parse_tools_csv(raw: str | None) -> list[str] | None:
    """Parse a comma-separated tool list into a strict client-side allowlist.

    The same value is also forwarded to the PostHog MCP server via the
    ``tools=`` query param (see :meth:`Settings.get_posthog_mcp_url`);
    applying it client-side as well guarantees the agent only ever sees the
    configured tool names, even if the server returns extras.

    Returns ``None`` when the setting is blank, which means "no client-side
    filter — trust whatever the server returns".
    """
    if not raw:
        return None
    names = [name.strip() for name in raw.split(",") if name.strip()]
    return names or None


def get_product_analyst_agent_tools() -> list:
    """Return the tool list for the Product Analyst sub-agent.

    Two PostHog MCP toolsets are registered when ``POSTHOG_API_KEY`` is
    configured: one targeting v1 (legacy list/get) and one targeting v2
    (SQL-first / query wrappers). If the key is unset both calls return
    ``None`` and the agent boots with an empty tool list — the prompt
    instructs the agent to refuse cleanly in that case.
    """
    tools: list = [
        get_current_date,
        read_staged_file,
        get_pdf_image,
        post_file_to_slack,
    ]

    for version, raw_tools in (
        (1, settings.POSTHOG_MCP_V1_TOOLS),
        (2, settings.POSTHOG_MCP_V2_TOOLS),
    ):
        tool_filter = _parse_tools_csv(raw_tools)
        # Skip a version entirely when no tools are configured for it — there
        # is no point opening an MCP session that exposes nothing.
        if tool_filter is None:
            continue
        toolset = build_posthog_mcp_toolset(
            tool_filter=tool_filter,
            version=version,
        )
        if toolset is not None:
            tools.append(toolset)

    try:
        tool_names = [
            getattr(tool, "name", getattr(tool, "__name__", repr(tool)))
            for tool in tools
        ]
        logger.info(
            "product_analyst_sub_agent_registering_tools",
            len=len(tool_names),
            tool_names=tool_names,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("could_not_log_product_analyst_sub_agent_tool_names", error=e)

    return tools
