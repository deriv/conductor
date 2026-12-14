"""Shared PostHog MCP toolset builder.

Any agent that wants access to PostHog analytics tools (trends, funnels,
session recordings, error tracking, etc.) should call
:func:`build_posthog_mcp_toolset` and append the result to its tool list.

PostHog ships two MCP server versions selected via the
``x-posthog-mcp-version`` request header (see PostHog's "Implementing MCP
tools" handbook). v1 is the legacy CRUD/list/get surface; v2 is SQL-first
and exposes query wrappers + ``execute-sql`` / ``read-data-schema`` instead
of most list/get tools. Callers that want full coverage open one toolset
per version with disjoint ``tool_filter`` allowlists.

The builder reads configuration from the centralised :mod:`src.config.settings`
(``POSTHOG_API_KEY``, ``POSTHOG_MCP_REGION``, ``POSTHOG_MCP_V1_TOOLS``,
``POSTHOG_MCP_V2_TOOLS`` ...). When ``POSTHOG_API_KEY`` is unset, the
function returns ``None`` so callers can gracefully run without PostHog
instead of crashing at startup.

The toolset uses :class:`RetryingSanitizedMCPToolSet` from
:mod:`src.tools.sanitized_mcp` rather than the vanilla ADK ``MCPToolset``
because Anthropic Claude validates tool ``input_schema`` against JSON Schema
draft 2020-12; the proto round-trip in ADK emits uppercase type names and
snake_case keywords in nested schemas that Anthropic rejects with a 400. The
retrying wrapper also handles transient Streamable-HTTP session failures with
bounded exponential-backoff so a single dropped GET stream does not
permanently lose the toolset for the remainder of the agent turn. See
:mod:`src.tools.sanitized_mcp` for the full explanation.

Tool naming
-----------
Every PostHog MCP tool is exposed to the LLM with a ``posthog_`` prefix
applied by ADK's :meth:`BaseToolset.get_tools_with_prefix`
(see :data:`_POSTHOG_TOOL_NAME_PREFIX`). For example,
``execute-sql`` becomes ``posthog_execute-sql`` and ``query-funnel`` becomes
``posthog_query-funnel``. The original kebab-case body is preserved because
those names come straight from the PostHog MCP server and are referenced
verbatim in PostHog's documentation. The prefix exists so that PostHog's
``execute-sql`` is never confused with Supabase MCP's ``execute_sql`` when
both happen to be visible to the same operator (e.g. across the
orchestrator's sub-agent fleet). Server-side and client-side ``tool_filter``
allowlists, the URL ``tools=`` query param, and the actual MCP request all
continue to use the unprefixed names.
"""

from __future__ import annotations

from collections.abc import Sequence

from google.adk.tools.mcp_tool.mcp_toolset import StreamableHTTPConnectionParams

from src.config.settings import settings
from src.logging import get_logger

from .sanitized_mcp import RetryingSanitizedMCPToolSet

logger = get_logger(__name__)


_SUPPORTED_VERSIONS: frozenset[int] = frozenset({1, 2})

# Prefix applied to every PostHog MCP tool name before it reaches the LLM.
# ADK's ``BaseToolset.get_tools_with_prefix`` joins this with the original
# tool name using a single underscore, so ``execute-sql`` becomes
# ``posthog_execute-sql`` and ``query-funnel`` becomes ``posthog_query-funnel``.
# The kebab-case body of each tool name is preserved on purpose — those names
# come from the PostHog MCP server and are referenced verbatim in PostHog's
# own documentation. The prefix is purely a presentation layer concern: the
# server-side ``tools=`` URL allowlist (see :meth:`Settings.get_posthog_mcp_url`),
# the client-side ``tool_filter`` allowlist, and the actual MCP request to
# the PostHog server all continue to use the unprefixed names.
#
# Disambiguating with this prefix matters because PostHog v2 ships a tool
# named ``execute-sql`` that is structurally similar to Supabase MCP's
# ``execute_sql``; without the prefix,
# operators inspecting cross-agent traces could easily confuse the two.
_POSTHOG_TOOL_NAME_PREFIX = "posthog"


def build_posthog_mcp_toolset(
    tool_filter: Sequence[str] | None = None,
    *,
    version: int = 1,
) -> RetryingSanitizedMCPToolSet | None:
    """Build a PostHog MCP toolset when ``POSTHOG_API_KEY`` is configured.

    Args:
        tool_filter: Optional allowlist of PostHog MCP tool names. When
            provided, only tools whose ``name`` is in this list are
            exposed to the agent — any other tool the server returns
            (including accidentally-enabled write tools such as
            ``dashboard-create``, ``survey-delete``,
            ``event-definition-update``) is filtered out at the ADK
            layer. Pass this for any agent that must be strictly
            read-only, regardless of the server-side
            ``POSTHOG_MCP_V*_TOOLS`` / ``POSTHOG_MCP_FEATURES`` URL params.
        version: PostHog MCP server version to talk to (``1`` or ``2``).
            Communicated via the ``x-posthog-mcp-version`` request header
            and used to pick which ``POSTHOG_MCP_V*_TOOLS`` allowlist gets
            forwarded to the server in the ``tools=`` query param.

    Returns ``None`` (and logs an informational message) when the key is
    absent or the toolset fails to initialise, so the caller agent still
    starts cleanly without PostHog.

    """
    if version not in _SUPPORTED_VERSIONS:
        # Defensive: keep the surface tight so a typo can't silently send
        # a bogus version header to PostHog. Validation is done locally
        # (no user-supplied input flows here in practice) so a strict
        # rejection is fine.
        raise ValueError(
            f"Unsupported PostHog MCP version {version!r}; expected one of "
            f"{sorted(_SUPPORTED_VERSIONS)}"
        )

    if not settings.posthog_mcp_enabled:
        logger.info("posthog_mcp_disabled_posthog_api_key_not_set")
        return None
    try:
        kwargs: dict = {
            "connection_params": StreamableHTTPConnectionParams(
                url=settings.get_posthog_mcp_url(version=version),
                headers={
                    "Authorization": f"Bearer {settings.POSTHOG_API_KEY}",
                    "x-posthog-mcp-version": str(version),
                },
            ),
            "tool_name_prefix": _POSTHOG_TOOL_NAME_PREFIX,
        }
        if tool_filter is not None:
            kwargs["tool_filter"] = list(tool_filter)
        return RetryingSanitizedMCPToolSet(**kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "failed_to_initialize_posthog_mcp_v_toolset", version=version, error=exc
        )
        return None
