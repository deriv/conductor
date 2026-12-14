"""Tests for the spec_agent design-system fetch tool."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from spec_agent.tools import design_system_tool


def test_fetch_design_system_guide_raises_when_no_credentials_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the GitHub App configured, fail fast with a clear error."""
    monkeypatch.setattr(
        design_system_tool.settings,
        "SPEC_AGENT_DESIGN_SYSTEM_README_URL",
        "https://raw.githubusercontent.com/your-org/your-design-system/main/README.md",
    )
    monkeypatch.setattr(
        design_system_tool.github_app_auth, "resolve_token", lambda org: None
    )

    with pytest.raises(ValueError, match="No GitHub credentials available"):
        design_system_tool.fetch_design_system_guide()


def test_fetch_design_system_guide_raises_when_readme_url_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a configured README URL, fail fast instead of fetching nothing."""
    monkeypatch.setattr(
        design_system_tool.settings, "SPEC_AGENT_DESIGN_SYSTEM_README_URL", ""
    )

    with pytest.raises(ValueError, match="SPEC_AGENT_DESIGN_SYSTEM_README_URL"):
        design_system_tool.fetch_design_system_guide()


def test_fetch_design_system_guide_uses_github_app_installation_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tool mints a per-org GitHub App installation token for auth."""
    monkeypatch.setattr(
        design_system_tool.settings,
        "SPEC_AGENT_DESIGN_SYSTEM_README_URL",
        "https://raw.githubusercontent.com/your-org/your-intelligence-layer/main/README.md",
    )
    monkeypatch.setattr(
        design_system_tool.github_app_auth,
        "resolve_token",
        lambda org: f"minted-for-{org}",
    )

    response = Mock()
    response.text = "# Design system guide"
    response.raise_for_status = Mock()
    get_mock = Mock(return_value=response)
    monkeypatch.setattr(design_system_tool.httpx, "get", get_mock)

    result = design_system_tool.fetch_design_system_guide()

    assert result == "# Design system guide"
    assert get_mock.call_args.kwargs["headers"]["Authorization"] == (
        "token minted-for-your-org"
    )
