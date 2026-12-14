"""Shared TestMu AI (formerly LambdaTest) MCP toolset builder.

Any agent that wants TestMu cloud testing tools (HyperExecute YAML, automation
triage, SmartUI visual diffs, accessibility scans, app upload) should call
:func:`build_testmu_mcp_toolset` and append the result to its tool list.

The builder reads configuration from :mod:`src.config.settings`
(``TESTMU_USERNAME``, ``TESTMU_ACCESS_KEY``,
``TESTMU_MCP_URL``, ``TESTMU_MCP_TOOLS``). When credentials are unset, the
function returns ``None`` so callers can boot without TestMu instead of
crashing at startup.

Transport
---------
TestMu's official MCP server is remote Streamable HTTP at
``https://mcp.lambdatest.com/mcp``. Authentication uses the same username +
access key as the TestMu/LambdaTest REST APIs, placed only in HTTP headers
(Basic auth plus ``username`` / ``accessKey``). Credentials are never argv.

Tool naming
-----------
Every TestMu MCP tool is exposed to the LLM with a ``testmu_`` prefix applied
by ADK's :meth:`BaseToolset.get_tools_with_prefix`. The ``tool_filter``
allowlist and the actual MCP request continue to use the unprefixed names
from the TestMu server.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Sequence
from urllib.parse import urlparse

from google.adk.tools import FunctionTool
from google.adk.tools.mcp_tool.mcp_session_manager import (
    StreamableHTTPConnectionParams,
)

from src.config.settings import settings
from src.logging import get_logger
from src.tools.sanitized_mcp import RetryingSanitizedMCPToolSet

logger = get_logger(__name__)

_TESTMU_TOOL_NAME_PREFIX = "testmu"
_DEFAULT_MCP_URL = "https://mcp.lambdatest.com/mcp"


def _fingerprint(secret: str) -> str:
    """Return a short sha256 prefix for log correlation without leaking secrets."""
    return hashlib.sha256(secret.encode()).hexdigest()[:8]


def _parse_tools_csv(raw: str) -> list[str] | None:
    """Parse a comma-separated tool allowlist; return ``None`` when empty."""
    tokens = [token.strip() for token in raw.split(",") if token.strip()]
    return tokens or None


def _basic_auth_header(username: str, access_key: str) -> str:
    """Return an HTTP Basic Authorization value for *username* / *access_key*."""
    token = base64.b64encode(f"{username}:{access_key}".encode()).decode("ascii")
    return f"Basic {token}"


def _mcp_url_is_https(url: str) -> bool:
    """Return True when *url* is https (required for credentialed MCP)."""
    parsed = urlparse(url)
    return parsed.scheme == "https" and bool(parsed.netloc)


def build_testmu_mcp_toolset(
    tool_filter: Sequence[str] | None = None,
) -> RetryingSanitizedMCPToolSet | None:
    """Build a TestMu MCP toolset when credentials are configured.

    Args:
        tool_filter: Optional allowlist of TestMu MCP tool names. When
            provided, only tools whose ``name`` is in this list are exposed
            to the agent. When omitted, ``settings.TESTMU_MCP_TOOLS`` is used.

    Returns ``None`` (and logs an informational message) when credentials are
    absent, the URL is not HTTPS, or the toolset fails to initialise.

    """
    if not settings.testmu_mcp_enabled:
        logger.info("testmu_mcp_disabled_credentials_not_set")
        return None

    mcp_url = (settings.TESTMU_MCP_URL or _DEFAULT_MCP_URL).strip()
    if not _mcp_url_is_https(mcp_url):
        logger.warning(
            "testmu_mcp_url_must_be_https",
            hint="Set TESTMU_MCP_URL to https://mcp.lambdatest.com/mcp",
        )
        return None

    username = settings.testmu_username
    access_key = settings.testmu_access_key
    resolved_filter = (
        list(tool_filter)
        if tool_filter is not None
        else _parse_tools_csv(settings.TESTMU_MCP_TOOLS)
    )

    try:
        kwargs: dict = {
            "connection_params": StreamableHTTPConnectionParams(
                url=mcp_url,
                headers={
                    "Authorization": _basic_auth_header(username, access_key),
                    "username": username,
                    "accessKey": access_key,
                },
                timeout=settings.TESTMU_MCP_CONNECT_TIMEOUT,
                sse_read_timeout=settings.TESTMU_MCP_SSE_READ_TIMEOUT,
            ),
            "tool_name_prefix": _TESTMU_TOOL_NAME_PREFIX,
            "max_retries": settings.TESTMU_MCP_MAX_RETRIES,
        }
        if resolved_filter is not None:
            kwargs["tool_filter"] = resolved_filter
        toolset = RetryingSanitizedMCPToolSet(**kwargs)
        logger.info(
            "testmu_mcp_toolset_initialised",
            username_fp=_fingerprint(username),
            access_key_fp=_fingerprint(access_key),
            url=mcp_url,
            tools=resolved_filter,
        )
        return toolset
    except Exception as exc:  # noqa: BLE001
        logger.warning("failed_to_initialize_testmu_mcp_toolset", error=exc)
        return None


def testmu_check_configuration() -> dict[str, str | bool | list[str]]:
    """Report whether TestMu MCP credentials and HTTPS URL are ready."""
    mcp_url = (settings.TESTMU_MCP_URL or _DEFAULT_MCP_URL).strip()
    if not settings.testmu_mcp_enabled:
        return {
            "mcp_configured": False,
            "server_ready": False,
            "message": (
                "TestMu MCP is not configured in this environment. "
                "Set TESTMU_USERNAME and TESTMU_ACCESS_KEY "
                "in the server environment. "
                "Do not claim API access is restricted without calling this tool first."
            ),
        }

    if not _mcp_url_is_https(mcp_url):
        return {
            "mcp_configured": True,
            "server_ready": False,
            "url": mcp_url,
            "message": (
                "TestMu credentials are set, but TESTMU_MCP_URL is not HTTPS. "
                "Set TESTMU_MCP_URL=https://mcp.lambdatest.com/mcp. "
                "Do not call testmu_* tools until server_ready is true."
            ),
        }

    return {
        "mcp_configured": True,
        "server_ready": True,
        "url": mcp_url,
        "message": (
            "TestMu MCP is configured (Streamable HTTP). Call testmu_* tools now "
            "(e.g. testmu_setupTestMuAutomateTests, testmu_getAccessibilityReport, "
            "testmu_upload_app, testmu_fetchAutomationScreenshots). "
            "HARD RULE: named phone/tablet → real-device Appium via mobile_tool "
            "(never HyperExecute YAML as the interactive session). "
            "Website/layout on phone: Playwright Node SDK with Windows Chrome "
            "authoring, then a final isRealMobile pass. "
            "Custom native app: testmu_upload_app then mobile_tool start with "
            f"appPath custom_id (Your Org Android="
            f"{settings.MOBILE_TOOL_ANDROID_APP}, iOS="
            f"{settings.MOBILE_TOOL_IOS_APP}). "
            "If testmu_* tools are missing from Available tools, the HTTP MCP "
            "session failed to start — check egress to mcp.lambdatest.com."
        ),
    }


def build_testmu_configuration_tool() -> FunctionTool:
    """Always-available diagnostic for TestMu MCP availability."""
    from src.tools.async_offload import offload_sync_tool

    wrapped = offload_sync_tool(testmu_check_configuration)
    return wrapped if isinstance(wrapped, FunctionTool) else FunctionTool(func=wrapped)
