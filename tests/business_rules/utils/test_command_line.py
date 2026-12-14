"""Tests for command line utility security validations."""

from unittest.mock import patch

from src.utils import command_line_allowed_paths as cl


class TestGhApiRestriction:
    """Test that gh api commands are completely blocked."""

    def test_gh_api_blocked(self) -> None:
        """Test that 'gh api' subcommand is not in allowed list."""
        # gh api should not be in the allowed subcommands
        assert "api" not in cl.SAFE_COMMANDS["gh"]  # nosec

    def test_gh_api_command_blocked(self) -> None:
        """Test that 'gh api' command is rejected."""
        with patch.object(cl, "validate_path", return_value=True):
            # Any gh api command should be blocked
            assert cl.is_command_safe(["gh", "api", "/user"]) is False  # nosec
            assert cl.is_command_safe(["gh", "api", "repos/owner/repo/issues"]) is False  # nosec

    def test_gh_api_with_get_method_blocked(self) -> None:
        """Test that 'gh api' with GET method is blocked."""
        with patch.object(cl, "validate_path", return_value=True):
            assert cl.is_command_safe(["gh", "api", "-X", "GET", "/user"]) is False  # nosec
            assert (
                cl.is_command_safe(["gh", "api", "--method", "GET", "/user"]) is False
            )  # nosec
            assert cl.is_command_safe(["gh", "api", "--method=GET", "/user"]) is False  # nosec

    def test_gh_api_with_post_method_blocked(self) -> None:
        """Test that 'gh api' with POST method is blocked."""
        with patch.object(cl, "validate_path", return_value=True):
            assert (
                cl.is_command_safe(
                    ["gh", "api", "-X", "POST", "/repos/owner/repo/issues"]
                )
                is False
            )  # nosec

    def test_gh_api_with_delete_method_blocked(self) -> None:
        """Test that 'gh api' with DELETE method is blocked."""
        with patch.object(cl, "validate_path", return_value=True):
            assert (
                cl.is_command_safe(
                    ["gh", "api", "-X", "DELETE", "/repos/owner/repo/branches/test"]
                )
                is False
            )  # nosec
            assert (
                cl.is_command_safe(
                    [
                        "gh",
                        "api",
                        "--method",
                        "DELETE",
                        "/repos/owner/repo/git/refs/heads/test",
                    ]
                )
                is False
            )  # nosec

    def test_gh_api_with_put_method_blocked(self) -> None:
        """Test that 'gh api' with PUT method is blocked."""
        with patch.object(cl, "validate_path", return_value=True):
            assert (
                cl.is_command_safe(["gh", "api", "-X", "PUT", "/repos/owner/repo"])
                is False
            )  # nosec

    def test_gh_api_with_patch_method_blocked(self) -> None:
        """Test that 'gh api' with PATCH method is blocked."""
        with patch.object(cl, "validate_path", return_value=True):
            assert (
                cl.is_command_safe(["gh", "api", "-X", "PATCH", "/repos/owner/repo"])
                is False
            )  # nosec

    def test_gh_allowed_subcommands_still_work(self) -> None:
        """Test that other gh subcommands are still allowed."""
        with patch.object(cl, "validate_path", return_value=True):
            # These should still be allowed
            assert cl.is_command_safe(["gh", "pr", "list"]) is True  # nosec


class TestUrlValidation:
    """Test URL validation for both SSH and HTTPS formats."""

    def test_ssh_url_validation_allowed_domain(self) -> None:
        """Test that SSH URLs with allowed domains are accepted."""
        # SSH format: git@domain:path/to/repo.git
        ssh_url = "git@github.com:your-org/business-rules.git"
        assert cl._validate_url(ssh_url) is True  # nosec

    def test_ssh_url_validation_different_org(self) -> None:
        """Test that SSH URLs with different orgs but same domain are accepted."""
        ssh_url = "git@github.com:conductor-bot/conductor.git"
        assert cl._validate_url(ssh_url) is True  # nosec

    def test_ssh_url_validation_disallowed_domain(self) -> None:
        """Test that SSH URLs with disallowed domains are rejected."""
        ssh_url = "git@badsite.com:owner/repo.git"
        assert cl._validate_url(ssh_url) is False  # nosec

    def test_https_url_validation_allowed_domain(self) -> None:
        """Test that HTTPS URLs with allowed domains are accepted."""
        https_url = "https://github.com/your-org/business-rules.git"
        assert cl._validate_url(https_url) is True  # nosec

    def test_https_url_validation_api_github(self) -> None:
        """Test that GitHub API URLs are accepted."""
        api_url = "https://api.github.com/repos/your-org/business-rules"
        assert cl._validate_url(api_url) is True  # nosec

    def test_https_url_validation_raw_githubusercontent(self) -> None:
        """Test that raw.githubusercontent.com URLs are accepted."""
        raw_url = (
            "https://raw.githubusercontent.com/your-org/business-rules/master/README.md"
        )
        assert cl._validate_url(raw_url) is True  # nosec

    def test_https_url_validation_disallowed_domain(self) -> None:
        """Test that HTTPS URLs with disallowed domains are rejected."""
        bad_url = "https://badsite.com/repo.git"
        assert cl._validate_url(bad_url) is False  # nosec

    def test_git_clone_with_ssh_url(self) -> None:
        """Test that git clone commands with SSH URLs are validated correctly."""
        with (
            patch.object(cl, "validate_path", return_value=True),
            patch.object(cl.settings, "ALLOWED_GITHUB_ORGS", ""),
        ):
            # Should pass with allowed GitHub domain
            cmd = [
                "git",
                "clone",
                "--depth",
                "1",
                "git@github.com:your-org/business-rules.git",
                "/tmp/test",
            ]  # nosec
            assert cl.is_command_safe(cmd) is True  # nosec

    def test_git_clone_with_https_url(self) -> None:
        """Test that git clone commands with HTTPS URLs are validated correctly."""
        with (
            patch.object(cl, "validate_path", return_value=True),
            patch.object(cl.settings, "ALLOWED_GITHUB_ORGS", ""),
        ):
            # Should pass with allowed GitHub domain
            cmd = [
                "git",
                "clone",
                "https://github.com/your-org/business-rules.git",
                "/tmp/test",
            ]  # nosec
            assert cl.is_command_safe(cmd) is True  # nosec
