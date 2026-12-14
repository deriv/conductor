"""Tests for TestMu MCP toolset builder."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from src.config.settings import Settings
from src.tools import testmu_mcp as testmu_mcp_mod
from src.tools.testmu_mcp import build_testmu_mcp_toolset

_EXPECTED_DEFAULT_TOOLS = {
    "generateHyperExecuteYAML",
    "answerHyperExecuteQuery",
    "getHyperExecuteJobInfo",
    "getHyperExecuteJobSessions",
    "getHyperExecuteJobArtifacts",
    "getHyperExecuteJobLiveStream",
    "getAutomationTestDetails",
    "getAutomationTestCommandLogs",
    "getAutomationTestNetworkLogs",
    "getAutomationTestBrowserConsoleLogs",
    "getAutomationTestSeleniumLogs",
    "getSmartUIScreenshotInfo",
    "downloadSmartUIDomFiles",
    "getSmartUIResources",
    "summarizeSmartUIPixelDiff",
    "summarizeSmartUILayoutDiff",
    "summarizeSmartUIDomDiff",
    "analyzeSmartUIHumanDiff",
    "analyzeSmartUIRun",
    "uploadSmartUIScreenshots",
    "getAccessibilityReport",
    "getAccessibilityScanReport",
    "getAccessibilityScanIssues",
    "analyzeAppViaTunnel",
    "buildLocalAppForAnalysis",
    "upload_app",
}


class TestTestmuDefaultToolAllowlist:
    def test_default_allowlist_covers_hyperexecute_smartui_and_a11y(self) -> None:
        default = Settings.model_fields["TESTMU_MCP_TOOLS"].default
        tools = {t.strip() for t in default.split(",") if t.strip()}
        assert tools == _EXPECTED_DEFAULT_TOOLS  # nosec


class TestTestmuMcpEnabled:
    def test_disabled_when_username_missing(self) -> None:
        s = Settings(TESTMU_USERNAME="", TESTMU_ACCESS_KEY="key")
        assert s.testmu_mcp_enabled is False  # nosec

    def test_disabled_when_access_key_missing(self) -> None:
        s = Settings(TESTMU_USERNAME="user", TESTMU_ACCESS_KEY="")
        assert s.testmu_mcp_enabled is False  # nosec

    def test_enabled_when_both_set(self) -> None:
        s = Settings(TESTMU_USERNAME="user", TESTMU_ACCESS_KEY="key")
        assert s.testmu_mcp_enabled is True  # nosec


class TestBuildTestmuMcpToolset:
    def test_returns_none_when_credentials_missing(self) -> None:
        with patch("src.tools.testmu_mcp.settings") as mock_settings:
            mock_settings.testmu_mcp_enabled = False
            assert build_testmu_mcp_toolset() is None  # nosec

    def test_returns_none_when_url_is_not_https(self) -> None:
        with patch("src.tools.testmu_mcp.settings") as mock_settings:
            mock_settings.testmu_mcp_enabled = True
            mock_settings.TESTMU_MCP_URL = "http://mcp.lambdatest.com/mcp"
            mock_settings.testmu_username = "user"
            mock_settings.testmu_access_key = "secret"
            assert build_testmu_mcp_toolset() is None  # nosec

    def test_builds_toolset_with_filter(self) -> None:
        tool_filter = ["generateHyperExecuteYAML", "getAutomationTestDetails"]
        with (
            patch("src.tools.testmu_mcp.settings") as mock_settings,
            patch(
                "src.tools.testmu_mcp.RetryingSanitizedMCPToolSet"
            ) as mock_toolset_cls,
        ):
            mock_settings.testmu_mcp_enabled = True
            mock_settings.TESTMU_MCP_URL = "https://mcp.lambdatest.com/mcp"
            mock_settings.testmu_username = "user"
            mock_settings.testmu_access_key = "secret"
            mock_settings.TESTMU_MCP_CONNECT_TIMEOUT = 60.0
            mock_settings.TESTMU_MCP_SSE_READ_TIMEOUT = 300.0
            mock_settings.TESTMU_MCP_MAX_RETRIES = 3
            mock_toolset_cls.return_value = MagicMock()

            result = build_testmu_mcp_toolset(tool_filter=tool_filter)

            assert result is not None  # nosec
            mock_toolset_cls.assert_called_once()
            call_kwargs = mock_toolset_cls.call_args.kwargs
            assert call_kwargs["tool_filter"] == tool_filter  # nosec
            assert call_kwargs["tool_name_prefix"] == "testmu"  # nosec
            headers = call_kwargs["connection_params"].headers
            assert headers["username"] == "user"  # nosec
            assert headers["accessKey"] == "secret"  # nosec
            assert headers["Authorization"].startswith("Basic ")  # nosec
            assert "secret" not in str(call_kwargs["connection_params"].url)  # nosec

    def test_returns_none_on_init_failure(self) -> None:
        with (
            patch("src.tools.testmu_mcp.settings") as mock_settings,
            patch(
                "src.tools.testmu_mcp.RetryingSanitizedMCPToolSet",
                side_effect=RuntimeError("boom"),
            ),
        ):
            mock_settings.testmu_mcp_enabled = True
            mock_settings.TESTMU_MCP_URL = "https://mcp.lambdatest.com/mcp"
            mock_settings.testmu_username = "user"
            mock_settings.testmu_access_key = "secret"
            mock_settings.TESTMU_MCP_CONNECT_TIMEOUT = 60.0
            mock_settings.TESTMU_MCP_SSE_READ_TIMEOUT = 300.0
            mock_settings.TESTMU_MCP_MAX_RETRIES = 3
            mock_settings.TESTMU_MCP_TOOLS = "generateHyperExecuteYAML"
            assert build_testmu_mcp_toolset() is None  # nosec


class TestTestmuConfigurationTool:
    def test_reports_missing_credentials(self) -> None:
        with patch("src.tools.testmu_mcp.settings") as mock_settings:
            mock_settings.testmu_mcp_enabled = False
            mock_settings.TESTMU_MCP_URL = "https://mcp.lambdatest.com/mcp"
            result = testmu_mcp_mod.testmu_check_configuration()
            assert result["mcp_configured"] is False  # nosec
            assert result["server_ready"] is False  # nosec
            assert "TESTMU_USERNAME" in result["message"]  # nosec

    def test_reports_configured_and_server_ready(self) -> None:
        with patch("src.tools.testmu_mcp.settings") as mock_settings:
            mock_settings.testmu_mcp_enabled = True
            mock_settings.TESTMU_MCP_URL = "https://mcp.lambdatest.com/mcp"
            mock_settings.MOBILE_TOOL_ANDROID_APP = "your-app-prod-android"
            mock_settings.MOBILE_TOOL_IOS_APP = "your-app-prod-ios"
            result = testmu_mcp_mod.testmu_check_configuration()
            assert result["mcp_configured"] is True  # nosec
            assert result["server_ready"] is True  # nosec
            assert "testmu_setupTestMuAutomateTests" in result["message"]  # nosec

    def test_reports_non_https_url(self) -> None:
        with patch("src.tools.testmu_mcp.settings") as mock_settings:
            mock_settings.testmu_mcp_enabled = True
            mock_settings.TESTMU_MCP_URL = "http://mcp.example.invalid/mcp"
            result = testmu_mcp_mod.testmu_check_configuration()
            assert result["mcp_configured"] is True  # nosec
            assert result["server_ready"] is False  # nosec
            assert "HTTPS" in result["message"]  # nosec
