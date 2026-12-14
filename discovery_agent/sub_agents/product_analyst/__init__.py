"""Product Analyst sub-agent for the Web Quality Automation Engineer.

This package defines :data:`product_analyst_agent`, a read-only
product-analytics specialist backed by the PostHog MCP server. It is
registered as a sub-agent under the parent ``web_quality_automation_engineer``
(see :mod:`discovery_agent.agent`) and is delegated to whenever a task
requires real usage data from PostHog — funnels, paths, retention, trend
queries, session recordings / mobile replays, error tracking, crashes / ANRs,
and logs — across both the web product and the native mobile app (each its
own PostHog project).

Key design choices:

* The sub-agent only owns PostHog MCP tools. It has no browser,
  filesystem, or GitHub tools — verification of findings and bug
  filing remain the parent's responsibility.
* PostHog ships two MCP server versions selected via the
  ``x-posthog-mcp-version`` header (v1 = legacy CRUD/list/get, v2 =
  SQL-first query wrappers + ``execute-sql`` / ``read-data-schema``). The
  sub-agent opens **both** in parallel so it can both pull list/get data
  and run query wrappers / HogQL SQL.
* All PostHog MCP tools are exposed to the LLM with a ``posthog_`` prefix
  (e.g. ``posthog_execute-sql``, ``posthog_query-funnel``). The prefix is
  applied by ADK's ``BaseToolset.get_tools_with_prefix`` via the
  ``tool_name_prefix`` argument set inside
  :func:`src.tools.posthog_mcp.build_posthog_mcp_toolset`. It exists so
  that PostHog's ``execute-sql`` is never confused with other MCP servers'
  ``execute_sql`` tools. Server-side and
  client-side allowlists keep using the unprefixed names.
* Each version's tool set is scoped twice: once server-side via the
  ``tools=`` URL query param (see
  :meth:`src.config.settings.Settings.get_posthog_mcp_url`) and once
  client-side via the matching ``POSTHOG_MCP_V1_TOOLS`` /
  ``POSTHOG_MCP_V2_TOOLS`` allowlist, so unexpected / write-capable PostHog
  tools cannot reach the agent even if the server returns them.
* If ``POSTHOG_API_KEY`` is not configured, the toolset builder returns
  ``None`` and the sub-agent boots with an empty tool list; the prompt
  instructs it to refuse cleanly in that case rather than inventing data.

Public symbols:

* :data:`product_analyst_agent` — the configured
  :class:`google.adk.agents.LlmAgent` instance. Import it from here rather
  than from :mod:`discovery_agent.sub_agents.product_analyst.agent` directly.
"""

from .agent import product_analyst_agent

__all__ = ["product_analyst_agent"]
