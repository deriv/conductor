"""Tool aggregation for the Product Analyst sub-agent.

The sub-agent is a read-only product-analytics specialist: it exposes two
PostHog MCP toolsets (one per server version, see PostHog's
``x-posthog-mcp-version`` header) built by
:func:`src.tools.posthog_mcp.build_posthog_mcp_toolset` and filtered
client-side by the comma-separated ``POSTHOG_MCP_V1_TOOLS`` /
``POSTHOG_MCP_V2_TOOLS`` settings.

Importers should call
:func:`discovery_agent.sub_agents.product_analyst.tools.tool_manager.get_product_analyst_agent_tools`
to get the final tool list; this package intentionally does not re-export
helpers to keep the import surface narrow.
"""
