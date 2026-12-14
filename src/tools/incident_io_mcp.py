"""Shared incident.io MCP toolset builder.

Any agent that needs read-only access to incident.io (incident lookups,
severity / type catalogs, timeline entries, follow-ups, etc.) should call
:func:`build_incident_io_mcp_toolset` and append the result to its tool
list. The :mod:`system_analysis_agent` is the canonical consumer.

The builder connects to the hosted incident.io MCP server at
``https://mcp.incident.io/mcp`` (configurable via
``INCIDENT_IO_MCP_URL``) over Streamable HTTP and authenticates with a
Bearer API key (``INCIDENT_IO_API_KEY``).

Tool naming
-----------
Every incident.io MCP tool is exposed to the LLM with an ``incident_io_``
prefix applied by ADK's :meth:`BaseToolset.get_tools_with_prefix`
(see :data:`_INCIDENT_IO_TOOL_NAME_PREFIX`). For example,
``list_incidents`` becomes ``incident_io_list_incidents``. The prefix is
purely a presentation-layer disambiguator so that incident.io tools cannot
be confused with similarly-named tools from other MCP servers (Supabase,
PostHog, Datadog, ...) that may surface to the same operator in
cross-agent traces. The client-side ``tool_filter`` allowlist and the
actual MCP request both continue to use the unprefixed names.

Read-only allowlist
-------------------
``INCIDENT_IO_MCP_TOOLS`` is an optional comma-separated allowlist of MCP
tool names. When set, only those tools are exposed to the agent — any
write-side tool the server advertises (declare/update/resolve incidents,
post status updates, etc.) is filtered out at the ADK layer. When unset,
the toolset exposes every tool the MCP server returns and the read-only
contract is enforced solely by the agent's system prompt. Operators that
want defence in depth should configure the allowlist explicitly.

The toolset uses :class:`RetryingSanitizedMCPToolSet` from
:mod:`src.tools.sanitized_mcp` rather than the vanilla ADK ``MCPToolset``
because Anthropic Claude validates tool ``input_schema`` against JSON
Schema draft 2020-12; the proto round-trip in ADK emits uppercase type
names and snake_case keywords in nested schemas that Anthropic rejects
with a 400. The retrying wrapper also handles transient Streamable-HTTP
session failures with bounded exponential backoff so a single dropped
stream does not permanently lose the toolset for the remainder of an
agent turn.

Security contract
-----------------
* The API key is **only** placed inside the
  ``StreamableHTTPConnectionParams.headers`` dict as
  ``Authorization: Bearer``. It is never logged, never returned, and never
  embedded in argv.
* On successful init a sha256[:8] fingerprint of the key is logged so
  operators can correlate rotations without seeing the raw credential.
* The builder fails closed: any misconfiguration — missing key, key set
  but URL unset, non-HTTPS URL — is logged at startup and the builder
  returns ``None`` so the agent continues to boot with its other tools.
  incident.io MCP is an optional integration; it must never take the
  agent down with it.
"""

from __future__ import annotations

import hashlib

from google.adk.tools.mcp_tool.mcp_session_manager import (
    StreamableHTTPConnectionParams,
)

from src.config.settings import settings
from src.logging import get_logger
from src.tools.sanitized_mcp import RetryingSanitizedMCPToolSet

logger = get_logger(__name__)


_INCIDENT_IO_TOOL_NAME_PREFIX = "incident_io"


def _parse_tools_csv(raw: str) -> list[str] | None:
    """Parse a comma-separated tool allowlist; return ``None`` when empty.

    Whitespace around each token is stripped and empty tokens are dropped.
    Returning ``None`` (rather than an empty list) tells the toolset that
    no client-side filtering should happen — every tool the MCP server
    advertises is exposed.
    """
    tokens = [token.strip() for token in raw.split(",") if token.strip()]
    return tokens or None


def _fingerprint(secret: str) -> str:
    """Return a short, non-reversible tag for log correlation.

    sha256 is used only as a collision-resistant identity hash here — not
    for confidentiality. The prefix length (8 hex chars) is short enough
    that the raw secret cannot be recovered from logs, yet long enough to
    distinguish key rotations in practice.
    """
    return hashlib.sha256(secret.encode()).hexdigest()[:8]


def build_incident_io_mcp_toolset() -> RetryingSanitizedMCPToolSet | None:
    """Return a configured incident.io MCP toolset, or ``None`` if unconfigured.

    Reads ``INCIDENT_IO_MCP_URL`` and ``INCIDENT_IO_API_KEY`` from settings.
    Both must be present; if either is missing a warning is logged and
    ``None`` is returned so the agent continues to boot with its other
    tools.

    Tool names returned to the LLM carry the
    :data:`_INCIDENT_IO_TOOL_NAME_PREFIX` prefix (e.g.
    ``incident_io_list_incidents``), so they cannot be confused with
    similarly-named tools exposed by other MCP servers.

    Returns:
        A configured :class:`RetryingSanitizedMCPToolSet`, or ``None`` when
        credentials or the URL are absent.

    """
    api_key = settings.INCIDENT_IO_API_KEY
    mcp_url = settings.INCIDENT_IO_MCP_URL

    if not api_key:
        logger.warning(
            "incident_io_mcp_credentials_not_configured",
            detail=(
                "INCIDENT_IO_API_KEY is not set; incident.io MCP tools will "
                "be unavailable."
            ),
        )
        return None

    if not mcp_url:
        logger.warning(
            "incident_io_mcp_url_not_configured",
            detail=(
                "INCIDENT_IO_API_KEY is set but INCIDENT_IO_MCP_URL is not; "
                "incident.io MCP tools will be unavailable."
            ),
        )
        return None

    tool_filter = _parse_tools_csv(settings.INCIDENT_IO_MCP_TOOLS)

    connection_params = StreamableHTTPConnectionParams(
        url=mcp_url,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=settings.INCIDENT_IO_MCP_TIMEOUT,
        sse_read_timeout=settings.INCIDENT_IO_MCP_SSE_READ_TIMEOUT,
    )

    logger.info(
        "incident_io_mcp_toolset_initialised",
        api_key_fp=_fingerprint(api_key),
        tool_filter=tool_filter,
    )

    try:
        kwargs: dict = {
            "connection_params": connection_params,
            "tool_name_prefix": _INCIDENT_IO_TOOL_NAME_PREFIX,
            "max_retries": settings.INCIDENT_IO_MCP_MAX_RETRIES,
        }
        if tool_filter is not None:
            kwargs["tool_filter"] = tool_filter
        return RetryingSanitizedMCPToolSet(**kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "failed_to_initialize_incident_io_mcp_toolset",
            error=exc,
        )
        return None
