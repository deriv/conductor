"""Tests for the Security Reviewer tool manager."""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
# Stub heavy/external tool modules to avoid import-time side effects. Restored
# afterwards so other test modules still see the real implementations.
_STUBBED_MODULE_NAMES = (
    "code_reviewer.tools.vulnerability_checker",
    "code_reviewer.tools.review_instructions",
    "src.tools.security_scanners",
    "src.tools.api_security",
    "src.tools.pentest",
)
_original_modules = {name: sys.modules.get(name) for name in _STUBBED_MODULE_NAMES}
for _mod in _STUBBED_MODULE_NAMES:
    sys.modules[_mod] = MagicMock()

from security_reviewer.tools import tool_manager as target_module  # noqa: E402

# Capture references to the stubs *now*, before restoring sys.modules below.
# Using these references in assertions ensures the function objects match
# what tool_manager captured during its (stubbed) import.
_pentest_stub = sys.modules["src.tools.pentest"]
_scanner_stub = sys.modules["src.tools.security_scanners"]

for _mod, _original in _original_modules.items():
    if _original is None:
        sys.modules.pop(_mod, None)
    else:
        sys.modules[_mod] = _original
sys.modules.pop("security_reviewer.tools.tool_manager", None)


def _tool_name(tool: object) -> str:
    """Comparable name for offloaded FunctionTools, AgentTools, and MagicMocks."""
    name = getattr(tool, "name", None)
    if isinstance(name, str):
        return name
    raw = getattr(tool, "__name__", None)
    if isinstance(raw, str):
        return raw
    mock_name = getattr(tool, "_mock_name", None)
    if isinstance(mock_name, str) and mock_name:
        return mock_name.rsplit(".", 1)[-1]
    return type(tool).__name__


def test_get_agent_tools_includes_github_review_bundle() -> None:
    """Security reviewer must include the standard github review bundle at the top."""
    tools = target_module.get_agent_tools()
    tool_names = {_tool_name(tool) for tool in tools}
    assert "get_pull_request_info" in tool_names  # nosec
    assert "review_pull_request" in tool_names  # nosec


def test_get_agent_tools_includes_static_scanners() -> None:
    """Tool list must include at least semgrep, gitleaks, bandit, and checkov."""
    tools = target_module.get_agent_tools()
    for expected in (
        _scanner_stub.run_semgrep,
        _scanner_stub.run_gitleaks,
        _scanner_stub.run_bandit,
        _scanner_stub.run_checkov,
        _scanner_stub.run_trivy,
        _scanner_stub.run_dependency_audit,
    ):
        assert expected in tools  # nosec


def test_get_agent_tools_includes_pentest_tier() -> None:
    """Tool list must include the gated pentest tools."""
    tools = target_module.get_agent_tools()
    assert _pentest_stub.run_zap_scan in tools  # nosec
    assert _pentest_stub.run_nuclei in tools  # nosec


def test_get_agent_tools_logs_tool_count() -> None:
    """Tool manager must log the configured tool count."""
    with patch.object(target_module, "logger") as mock_logger:
        tools = target_module.get_agent_tools()
    mock_logger.info.assert_called_once_with(
        "security_reviewer_tools_configured_total_tools",
        len=len(tools),
    )
