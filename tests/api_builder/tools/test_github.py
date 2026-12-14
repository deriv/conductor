"""Unit tests for the github tool."""

from collections.abc import Generator
from unittest.mock import MagicMock, call, patch

import pytest

import api_builder.tools.github


@pytest.fixture
def mock_logger() -> Generator[MagicMock]:
    """Mock the logger instance used in api_builder.tools.github."""
    # Use patch.object to ensure we patch the exact reference in the loaded module
    with patch.object(api_builder.tools.github, "logger") as mock:
        yield mock


@pytest.fixture
def mock_run_command() -> Generator[MagicMock]:
    """Mock the command_line.run_command function."""
    # Use patch.object to ensure we patch the exact reference in the loaded module
    with patch.object(api_builder.tools.github, "run_command") as mock:
        # Crucial: Set default return to empty string (success).
        # Otherwise, mock.startswith() returns a MagicMock (truthy),
        # triggering error blocks in the code.
        mock.return_value = ""
        yield mock


class TestCloneRepository:
    """Tests for clone_repository function (direct clone of upstream, no fork)."""

    @patch("api_builder.tools.github.validate_github_organization", return_value=True)
    @patch("api_builder.tools.github.os.listdir")
    @patch("tempfile.mkdtemp")
    @patch("shutil.rmtree")
    def test_clone_repository_success(
        self,
        mock_rmtree: MagicMock,
        mock_mkdtemp: MagicMock,
        mock_listdir: MagicMock,
        mock_validate_org: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        """Test that a repository is cloned directly from upstream."""
        mock_mkdtemp.return_value = "/tmp/mock_temp/github_tools_xyz"  # nosec
        mock_listdir.return_value = ["repo"]

        result = api_builder.tools.github.clone_repository(
            "https://github.com/owner/repo.git"
        )

        assert result == "/tmp/mock_temp/github_tools_xyz/repo"  # nosec
        mock_run_command.assert_called_once_with(
            ["git", "clone", "https://github.com/owner/repo.git"],
            working_directory="/tmp/mock_temp/github_tools_xyz",
        )
        mock_rmtree.assert_not_called()

    @patch("api_builder.tools.github.validate_github_organization", return_value=True)
    @patch("api_builder.tools.github.os.listdir", return_value=["repo"])
    @patch("tempfile.mkdtemp", return_value="/tmp/mock_temp/github_tools_xyz")
    def test_clone_repository_converts_ssh_to_https(
        self,
        _mock_mkdtemp: MagicMock,
        _mock_listdir: MagicMock,
        _mock_validate_org: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        """SSH URLs are normalized to HTTPS before cloning."""
        api_builder.tools.github.clone_repository("git@github.com:owner/repo.git")

        mock_run_command.assert_called_once_with(
            ["git", "clone", "https://github.com/owner/repo.git"],
            working_directory="/tmp/mock_temp/github_tools_xyz",
        )

    @patch("api_builder.tools.github.validate_github_organization", return_value=False)
    def test_clone_repository_org_not_allowed(
        self, mock_validate_org: MagicMock, mock_run_command: MagicMock
    ) -> None:
        """Test that cloning is rejected when the organization isn't allowed."""
        with pytest.raises(Exception) as excinfo:
            api_builder.tools.github.clone_repository(
                "https://github.com/evil/repo.git"
            )

        assert "organization validation failed" in str(excinfo.value)  # nosec
        mock_run_command.assert_not_called()

    @patch("api_builder.tools.github.validate_github_organization", return_value=True)
    @patch("tempfile.mkdtemp")
    @patch("shutil.rmtree")
    def test_clone_repository_exception_cleans_up(
        self,
        mock_rmtree: MagicMock,
        mock_mkdtemp: MagicMock,
        mock_validate_org: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        """Test that an unexpected exception during cloning is handled correctly."""
        mock_mkdtemp.return_value = "/tmp/mock_temp/error_repo"  # nosec
        mock_run_command.side_effect = RuntimeError("Unexpected crash")

        with pytest.raises(Exception) as excinfo:
            api_builder.tools.github.clone_repository("git@github.com:owner/repo.git")

        assert "Failed to clone repository" in str(excinfo.value)  # nosec
        mock_rmtree.assert_called_once_with(
            "/tmp/mock_temp/error_repo", ignore_errors=True
        )


class TestCreateBranch:
    """Tests for create_branch function."""

    def test_create_branch_success(self, mock_run_command: MagicMock) -> None:
        """Test that a branch is created successfully."""
        mock_run_command.return_value = ""  # All commands succeed

        result = api_builder.tools.github.create_branch("/repo", "new-feat")

        assert "created locally" in result  # nosec
        # Should fetch origin, then checkout
        CALL_COUNT = 2
        assert mock_run_command.call_count == CALL_COUNT  # nosec
        mock_run_command.assert_has_calls(
            [
                call(["git", "fetch", "origin"], working_directory="/repo"),
                call(
                    ["git", "checkout", "-b", "new-feat", "origin/master"],
                    working_directory="/repo",
                ),
            ]
        )

    def test_create_branch_fetch_fail(self, mock_run_command: MagicMock) -> None:
        """Test that a failure to fetch from origin is handled correctly."""
        mock_run_command.return_value = "Command failed with exit code 1"

        result = api_builder.tools.github.create_branch("/repo", "new-feat")

        assert "Failed to fetch from origin" in result  # nosec
        assert mock_run_command.call_count == 1  # nosec

    def test_create_branch_checkout_fail(self, mock_run_command: MagicMock) -> None:
        """Test that a failure to checkout a branch is handled correctly."""
        mock_run_command.side_effect = ["", "Command failed: branch exists"]

        result = api_builder.tools.github.create_branch("/repo", "duplicate")
        assert "Command failed: branch exists" in result  # nosec

    def test_create_branch_custom_base(self, mock_run_command: MagicMock) -> None:
        """Test that a branch can be created from a custom base branch."""
        mock_run_command.return_value = ""
        api_builder.tools.github.create_branch("/repo", "feat", from_branch="develop")

        # Verify origin/develop is used
        last_call = mock_run_command.call_args
        assert last_call[0][0] == ["git", "checkout", "-b", "feat", "origin/develop"]  # nosec


def test_switch_branch_uses_api_builder_command_runner(
    mock_run_command: MagicMock,
) -> None:
    with patch.object(
        api_builder.tools.github,
        "_switch_branch_with_runner",
        return_value="switched",
    ) as mock_switch:
        result = api_builder.tools.github.switch_branch("/repo", "qa/branch")

    assert result == "switched"  # nosec
    mock_switch.assert_called_once_with(
        "/repo",
        "qa/branch",
        command_runner=mock_run_command,
    )


class TestPushFiles:
    """Tests for push_files function."""

    def test_push_files_success(self, mock_run_command: MagicMock) -> None:
        """Test that files are pushed successfully."""
        mock_run_command.return_value = ""

        result = api_builder.tools.github.push_files(
            "/repo", "feat-branch", "Init commit"
        )

        assert "Pushed changes" in result  # nosec
        mock_run_command.assert_has_calls(
            [
                call(["git", "add", "."], working_directory="/repo"),
                call(["git", "commit", "-m", "Init commit"], working_directory="/repo"),
                call(
                    ["git", "push", "--set-upstream", "origin", "feat-branch"],
                    working_directory="/repo",
                ),
            ]
        )

    def test_push_files_add_fail(self, mock_run_command: MagicMock) -> None:
        """Test that a failure to add files is handled correctly."""
        mock_run_command.return_value = "Command failed: lock file exists"
        result = api_builder.tools.github.push_files("/repo", "b", "msg")
        assert "Failed to add files" in result  # nosec

    def test_push_files_nothing_to_commit(
        self, mock_run_command: MagicMock, mock_logger: MagicMock
    ) -> None:
        """Test that nothing is done when there is nothing to commit."""
        # Add succeeds, Commit fails (nothing to commit), Push succeeds
        mock_run_command.side_effect = [
            "",
            "Command failed... nothing to commit, working tree clean",
            "",
        ]

        result = api_builder.tools.github.push_files("/repo", "b", "msg")

        assert "Pushed changes" in result  # nosec
        mock_logger.info.assert_any_call(
            "git_commit_nothing_to_commit_proceeding_to_push"
        )
        # Ensure push was still called
        CALL_COUNT = 3
        assert mock_run_command.call_count == CALL_COUNT  # nosec

    def test_push_files_commit_error(self, mock_run_command: MagicMock) -> None:
        """Test that a failure to commit is handled correctly."""
        mock_run_command.side_effect = ["", "Command failed: fatal error", ""]
        result = api_builder.tools.github.push_files("/repo", "b", "msg")
        assert "Failed to commit" in result  # nosec

    def test_push_files_push_error(self, mock_run_command: MagicMock) -> None:
        """Test that a failure to push is handled correctly."""
        mock_run_command.side_effect = ["", "", "Command failed: permission denied"]
        result = api_builder.tools.github.push_files("/repo", "b", "msg")
        assert "Failed to push" in result  # nosec


class TestApplyPatch:
    """Tests for apply_patch function."""

    @patch("os.path.exists")
    def test_apply_patch_success(
        self, mock_exists: MagicMock, mock_run_command: MagicMock
    ) -> None:
        """Test that a patch is applied successfully."""
        mock_exists.return_value = True
        mock_run_command.return_value = ""

        result = api_builder.tools.github.apply_patch("/repo", "fix.patch")

        assert "Patch applied successfully" in result  # nosec
        mock_run_command.assert_called_once_with(
            ["git", "apply", "--index", "fix.patch"], working_directory="/repo"
        )

    @patch("os.path.exists")
    def test_apply_patch_file_not_found(
        self, mock_exists: MagicMock, mock_run_command: MagicMock
    ) -> None:
        """Test that a non-existent patch file is handled correctly."""
        mock_exists.return_value = False
        result = api_builder.tools.github.apply_patch("/repo", "missing.patch")
        assert "Error: Patch file not found" in result  # nosec
        mock_run_command.assert_not_called()

    @patch("os.path.exists")
    def test_apply_patch_conflict(
        self, mock_exists: MagicMock, mock_run_command: MagicMock
    ) -> None:
        """Test that a patch conflict is handled correctly."""
        mock_exists.return_value = True
        mock_run_command.return_value = "Command failed... patch does not apply"

        result = api_builder.tools.github.apply_patch("/repo", "conflict.patch")
        assert "Patch does not apply cleanly" in result  # nosec

    @patch("os.path.exists")
    def test_apply_patch_generic_failure(
        self,
        mock_exists: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        """Test that a generic failure to apply a patch is handled correctly."""
        mock_exists.return_value = True
        mock_run_command.return_value = "Command failed: unexpected error"

        result = api_builder.tools.github.apply_patch("/repo", "bad.patch")
        assert "Failed to apply patch" in result  # nosec
