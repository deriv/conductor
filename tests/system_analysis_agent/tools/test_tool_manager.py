"""Tests for system analysis agent tool manager."""

from unittest.mock import MagicMock, patch


def test_get_agent_tools_always_includes_skill_toolset() -> None:
    """get_agent_tools always includes the shared skill toolset (BigQuery routing, etc.)."""
    mock_skill_toolset = MagicMock(__name__="skill_toolset")
    captured_bundles: list = []

    def _capture_combine(*bundles: list) -> list:
        captured_bundles.extend(bundles)
        return [tool for group in bundles for tool in group]

    with (
        patch(
            "system_analysis_agent.tools.tool_manager.combine_tool_bundles",
            side_effect=_capture_combine,
        ),
        patch(
            "src.tools.bundles.build_combined_skill_toolset",
            return_value=mock_skill_toolset,
        ),
        patch(
            "system_analysis_agent.tools.tool_manager.filesystem_readonly_bundle",
            return_value=[],
        ),
        patch(
            "system_analysis_agent.tools.tool_manager.agent_utilities_bundle",
            return_value=[],
        ),
    ):
        from system_analysis_agent.tools.tool_manager import get_agent_tools

        tools = get_agent_tools()

    assert mock_skill_toolset in tools  # nosec
    assert [mock_skill_toolset] in captured_bundles  # nosec


def test_get_agent_tools_returns_non_empty_list() -> None:
    """get_agent_tools returns a non-empty list for a minimal specialist."""
    with (
        patch(
            "system_analysis_agent.tools.tool_manager.combine_tool_bundles",
            side_effect=lambda *args: [t for group in args for t in group],
        ),
        patch(
            "src.tools.bundles.build_combined_skill_toolset",
            return_value=MagicMock(__name__="skill_toolset"),
        ),
        patch(
            "system_analysis_agent.tools.tool_manager.filesystem_readonly_bundle",
            return_value=[MagicMock(__name__="read_staged_file")],
        ),
        patch(
            "system_analysis_agent.tools.tool_manager.agent_utilities_bundle",
            return_value=[MagicMock(__name__="generate_and_send_chart")],
        ),
    ):
        from system_analysis_agent.tools.tool_manager import get_agent_tools

        tools = get_agent_tools()

    assert isinstance(tools, list)  # nosec
    assert len(tools) > 0  # nosec


def test_get_agent_tools_scopes_datadog_to_service_filter() -> None:
    """include_datadog + datadog_service_filter wires the service-scoped toolset."""
    mock_toolset = MagicMock(__name__="datadog_toolset")
    captured_bundles: list = []

    def _capture_combine(*bundles: list) -> list:
        captured_bundles.extend(bundles)
        return [tool for group in bundles for tool in group]

    with (
        patch(
            "system_analysis_agent.tools.tool_manager.combine_tool_bundles",
            side_effect=_capture_combine,
        ),
        patch(
            "src.tools.bundles.build_combined_skill_toolset",
            return_value=MagicMock(__name__="skill_toolset"),
        ),
        patch(
            "system_analysis_agent.tools.tool_manager.filesystem_readonly_bundle",
            return_value=[],
        ),
        patch(
            "system_analysis_agent.tools.tool_manager.agent_utilities_bundle",
            return_value=[],
        ),
        patch(
            "src.tools.datadog_mcp.build_core_datadog_mcp_toolset",
            return_value=mock_toolset,
        ) as mock_build_core,
        patch(
            "src.tools.datadog_mcp.build_core_incident_analyst_datadog_mcp_toolset",
        ) as mock_build_core_incident,
    ):
        from system_analysis_agent.tools.tool_manager import get_agent_tools

        tools = get_agent_tools(
            include_datadog=True,
            datadog_service_filter="service:your-service",
        )

    mock_build_core.assert_called_once()
    assert (
        mock_build_core.call_args.kwargs["required_service_filter"]
        == "service:your-service"
    )  # nosec
    mock_build_core_incident.assert_not_called()
    assert mock_toolset in tools  # nosec
    assert [mock_toolset] in captured_bundles  # nosec
