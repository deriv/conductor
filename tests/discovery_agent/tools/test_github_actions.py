"""Unit tests for discovery_agent GitHub Actions tools."""

from unittest.mock import patch

from discovery_agent.tools import github_actions
from src.config.settings import Settings

_HUB_REPO = "your-org/conductor"
_WEBSITE_REPO = "your-org/your-repo"
_MOBILE_REPO = "your-org/your-mobile-app"
_HOME_APP_REPO = "your-org/home-app"
_SECONDARY_REPO = "your-org/your-secondary-app"
_DEFAULT_ALLOWLIST = (
    f"{_HUB_REPO},{_WEBSITE_REPO},{_MOBILE_REPO},{_HOME_APP_REPO},{_SECONDARY_REPO}"
)


class TestGitHubActionsAllowlist:
    """Actions tools are gated by DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS."""

    def test_allowlist_default_is_empty(self) -> None:
        field = Settings.model_fields["DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS"]
        assert field.default == ""  # nosec — configure via env var

    def test_quality_automation_repo_default_is_empty(self) -> None:
        field = Settings.model_fields["QUALITY_AUTOMATION_REPO"]
        assert field.default == ""  # nosec

    def test_hub_repo_default_is_empty(self) -> None:
        field = Settings.model_fields["DISCOVERY_AUTO_FIX_HUB_REPO"]
        assert field.default == ""  # nosec — configure via env var

    def test_app_fix_repo_default_is_empty(self) -> None:
        field = Settings.model_fields["DISCOVERY_APP_FIX_REPO"]
        assert field.default == ""  # nosec — configure via env var

    def test_validate_repo_allows_hub_and_target_repos(self) -> None:
        with patch.object(
            github_actions.settings,
            "DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS",
            _DEFAULT_ALLOWLIST,
        ):
            for repo in (
                _HUB_REPO,
                _WEBSITE_REPO,
                _MOBILE_REPO,
                _HOME_APP_REPO,
                _SECONDARY_REPO,
            ):
                assert github_actions._validate_repo(repo) is None  # nosec

    def test_validate_repo_rejects_other_repo(self) -> None:
        with patch.object(
            github_actions.settings,
            "DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS",
            _DEFAULT_ALLOWLIST,
        ):
            result = github_actions._validate_repo("someone/else")

        assert result is not None  # nosec
        assert "restricted to" in result  # nosec
        assert _HUB_REPO in result  # nosec
