"""Tests for the shared GitHub utility functions."""

from src.utils import github as github_utils


def test_extract_github_org_from_ssh_url() -> None:
    """Extract the owner from an SSH GitHub URL."""
    url = "git@github.com:your-org/business-rules.git"
    assert github_utils.extract_github_org_from_url(url) == "your-org"  # nosec


def test_extract_github_org_from_https_url() -> None:
    """Extract the owner from an HTTPS GitHub URL."""
    url = "https://github.com/your-org/business-rules.git"
    assert github_utils.extract_github_org_from_url(url) == "your-org"  # nosec


def test_validate_github_organization_allows_configured_org() -> None:
    """Allow URLs whose org appears in configured settings."""
    assert (
        github_utils.validate_github_organization(
            "https://github.com/your-org/business-rules.git",
            allowed_github_orgs="your-org,conductor-bot",
        )
        is True
    )  # nosec


def test_validate_github_organization_rejects_username_not_in_allowed_orgs(
    monkeypatch,
) -> None:
    """Reject URLs whose owner is only the GitHub username (no fork allowance)."""
    monkeypatch.setattr(
        github_utils.default_settings, "GITHUB_USERNAME", "conductor-bot"
    )

    assert (
        github_utils.validate_github_organization(
            "https://github.com/conductor-bot/business-rules.git",
            allowed_github_orgs="your-org,second-org,third-org",
        )
        is False
    )  # nosec


def test_validate_github_organization_rejects_unconfigured_org() -> None:
    """Reject URLs whose org is not in configured settings."""
    assert (
        github_utils.validate_github_organization(
            "https://github.com/other/repo.git",
            allowed_github_orgs="your-org,conductor-bot",
        )
        is False
    )  # nosec


def test_convert_https_to_ssh() -> None:
    """Convert HTTPS GitHub URLs to SSH format."""
    url = "https://github.com/your-org/business-rules.git"
    assert (
        github_utils.convert_https_to_ssh(url)
        == "git@github.com:your-org/business-rules.git"
    )  # nosec


def test_convert_https_to_ssh_passthrough_for_ssh() -> None:
    """Leave non-HTTPS URLs unchanged."""
    url = "git@github.com:your-org/business-rules.git"
    assert github_utils.convert_https_to_ssh(url) == url  # nosec
