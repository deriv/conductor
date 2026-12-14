"""Tests for DatadogSanitizedMCPToolset tool exposure."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from google.adk.tools import FunctionTool

from src.tools.datadog_mcp import (
    DatadogSanitizedMCPToolset,
    agent_facing_datadog_tool_names,
    build_core_datadog_mcp_toolset,
    ensure_dashboard_widget_mcp_url,
)
from src.tools.sanitized_mcp import RetryingSanitizedMCPToolSet


class TestEnsureDashboardWidgetMcpUrl:
    def test_appends_dashboards_and_widgets_when_missing(self) -> None:
        url = "https://mcp.datadoghq.com/v1/mcp?toolsets=core"
        resolved = ensure_dashboard_widget_mcp_url(url)
        assert "toolsets=core" in resolved  # nosec
        assert "dashboards" in resolved  # nosec
        assert "widgets" in resolved  # nosec

    def test_leaves_url_unchanged_when_toolsets_present(self) -> None:
        url = "https://mcp.datadoghq.com/v1/mcp?toolsets=core,dashboards,widgets"
        assert ensure_dashboard_widget_mcp_url(url) == url  # nosec


class TestAgentFacingDatadogToolNames:
    def test_replaces_get_widget_with_composite_name(self) -> None:
        names = agent_facing_datadog_tool_names(
            ["search_datadog_logs", "get_datadog_dashboard", "get_widget"]
        )
        assert names == [
            "search_datadog_logs",
            "get_datadog_dashboard",
            "get_dashboard_widget",
        ]  # nosec


def _make_mcp_tool(name: str) -> MagicMock:
    tool = MagicMock()
    tool.name = name
    tool.run_async = AsyncMock(return_value=f"raw-{name}")
    return tool


class TestDatadogSanitizedMCPToolsetGetTools:
    @pytest.mark.asyncio
    async def test_hides_get_widget_and_exposes_composite(self) -> None:
        mcp_tools = [
            _make_mcp_tool("get_datadog_dashboard"),
            _make_mcp_tool("get_widget"),
            _make_mcp_tool("search_datadog_logs"),
        ]

        toolset = DatadogSanitizedMCPToolset(
            connection_params=MagicMock(),
            dashboard_api_key="api-key",
            dashboard_app_key="app-key",
        )

        with patch.object(
            RetryingSanitizedMCPToolSet,
            "get_tools",
            new_callable=AsyncMock,
            return_value=mcp_tools,
        ):
            tools = await toolset.get_tools()

        tool_names = [getattr(t, "name", None) for t in tools]
        assert "get_widget" not in tool_names  # nosec
        assert "get_datadog_dashboard" in tool_names  # nosec
        assert "search_datadog_logs" in tool_names  # nosec
        assert "get_dashboard_widget" in tool_names  # nosec

        composite = next(
            t for t in tools if getattr(t, "name", None) == "get_dashboard_widget"
        )
        assert isinstance(composite, FunctionTool)  # nosec

    @pytest.mark.asyncio
    async def test_no_composite_when_get_widget_absent(self) -> None:
        mcp_tools = [
            _make_mcp_tool("search_datadog_logs"),
            _make_mcp_tool("get_datadog_metric"),
        ]

        toolset = DatadogSanitizedMCPToolset(
            connection_params=MagicMock(),
            dashboard_api_key="api-key",
            dashboard_app_key="app-key",
            resolved_tool_filter=[
                "search_datadog_logs",
                "get_datadog_metric",
                "get_widget",
            ],
        )

        with patch.object(
            RetryingSanitizedMCPToolSet,
            "get_tools",
            new_callable=AsyncMock,
            return_value=mcp_tools,
        ):
            with patch("src.tools.datadog_mcp.logger") as mock_logger:
                tools = await toolset.get_tools()

        tool_names = [getattr(t, "name", None) for t in tools]
        assert "get_dashboard_widget" not in tool_names  # nosec
        mock_logger.warning.assert_called_once()


class TestBuildCoreDatadogMcpToolset:
    def test_returns_none_when_api_key_missing(self) -> None:
        with patch("src.tools.datadog_mcp.settings") as mock_settings:
            mock_settings.CORE_DATADOG_API_KEY = None
            mock_settings.CORE_DATADOG_APPLICATION_KEY = "app-key"
            mock_settings.CORE_DATADOG_MCP_URL = "https://mcp.datadoghq.com/v1/mcp"
            assert build_core_datadog_mcp_toolset() is None  # nosec

    def test_returns_none_when_app_key_missing(self) -> None:
        with patch("src.tools.datadog_mcp.settings") as mock_settings:
            mock_settings.CORE_DATADOG_API_KEY = "api-key"
            mock_settings.CORE_DATADOG_APPLICATION_KEY = None
            mock_settings.CORE_DATADOG_MCP_URL = "https://mcp.datadoghq.com/v1/mcp"
            assert build_core_datadog_mcp_toolset() is None  # nosec

    def test_returns_none_when_mcp_url_missing(self) -> None:
        with patch("src.tools.datadog_mcp.settings") as mock_settings:
            mock_settings.CORE_DATADOG_API_KEY = "api-key"
            mock_settings.CORE_DATADOG_APPLICATION_KEY = "app-key"
            mock_settings.CORE_DATADOG_MCP_URL = None
            assert build_core_datadog_mcp_toolset() is None  # nosec

    def test_returns_toolset_when_configured(self) -> None:
        with patch("src.tools.datadog_mcp.settings") as mock_settings:
            mock_settings.CORE_DATADOG_API_KEY = "api-key"
            mock_settings.CORE_DATADOG_APPLICATION_KEY = "app-key"
            mock_settings.CORE_DATADOG_MCP_URL = (
                "https://mcp.datadoghq.com/v1/mcp?toolsets=core"
            )
            mock_settings.CORE_DATADOG_MCP_TIMEOUT = 30.0
            mock_settings.CORE_DATADOG_MCP_SSE_READ_TIMEOUT = 300.0
            mock_settings.CORE_DATADOG_MCP_MAX_RETRIES = 2
            mock_settings.DATADOG_QUERY_MAX_LENGTH = 2000

            toolset = build_core_datadog_mcp_toolset(
                required_service_filter="service:your-service",
            )

        assert isinstance(toolset, DatadogSanitizedMCPToolset)  # nosec
        assert toolset._required_service_filter == "service:your-service"  # nosec
