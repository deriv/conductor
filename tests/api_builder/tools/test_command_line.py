"""Tests for the /tmp-only command_line tool."""

import os
import tempfile
from collections.abc import Generator
from unittest.mock import MagicMock, patch

import httpx
import pytest

import src.tools.command_line_tmp_only as tools_cl
import src.utils.command_line_tmp_only as utils_cl

# --- Fixtures ---
from tests.conftest import restore_attrs, wrap_async_attrs


@pytest.fixture(autouse=True)
def _drive_run_command():
    originals = wrap_async_attrs(tools_cl, "run_command")
    yield
    restore_attrs(tools_cl, originals)


@pytest.fixture(autouse=True)
def mock_logger() -> Generator[MagicMock]:
    """Automatically mock the logger to prevent console output during tests."""
    with patch("src.tools.command_line_tmp_only.logger") as mock_log:
        yield mock_log


@pytest.fixture
def mock_path_validation() -> Generator[tuple[MagicMock, MagicMock]]:
    """Fixture to mock os.path.abspath and os.path.realpath.

    ``validate_path()`` also calls the *real* ``os.path.realpath`` internally
    to resolve ``tempfile.gettempdir()`` for its temp-dir special case (via
    ``current_session_workspace``/``ALLOWED_PATHS`` lookups). Since that
    patches the same global ``os.path.realpath``, a naive mock would make
    that internal lookup return whatever return_value/side_effect the test
    configured for the path under test. Passing the real temp dir straight
    through avoids that cross-talk.

    The real temp dir is resolved *before* patching, not by delegating to
    ``os.path.realpath`` from inside the patched side_effect: on Python 3.12,
    ``posixpath.realpath()`` resolves symlinks and then calls ``abspath()``
    on the result internally. If ``os.path.abspath`` is already mocked at
    that point (as it is here), that internal call would be intercepted too,
    corrupting the "real" resolution with whatever path the test under test
    configured. Python 3.13's ``realpath()`` no longer delegates to
    ``abspath()``, which is why this only broke on 3.12.
    """
    temp_dir = tempfile.gettempdir()
    real_temp_resolved = os.path.realpath(temp_dir, strict=False)

    with (
        patch("src.utils.command_line_tmp_only.os.path.abspath") as mock_abspath,
        patch("src.utils.command_line_tmp_only.os.path.realpath") as mock_realpath,
    ):
        mock_abspath.return_value = None
        mock_realpath.return_value = None

        def _realpath_side_effect(path: str, *args: object, **kwargs: object) -> str:
            if path == temp_dir:
                return real_temp_resolved
            if mock_realpath.side_effect is not _realpath_side_effect:
                raise AssertionError("unreachable")
            return mock_realpath.return_value

        mock_realpath.side_effect = _realpath_side_effect
        yield mock_abspath, mock_realpath


# --- Test validate_path ---


@pytest.mark.parametrize(
    "path, expected",
    [
        ("/tmp/test_file.txt", True),  # nosec
        ("/tmp", True),  # nosec
        ("/tmp/sub/dir", True),  # nosec
    ],
)
def test_validate_path_allowed(
    mock_path_validation: MagicMock, path: str, expected: bool
) -> None:
    """Test that paths within the /tmp-only allow-list are validated."""
    mock_abspath, mock_realpath = mock_path_validation

    mock_abspath.return_value = path
    mock_realpath.return_value = path

    assert utils_cl.validate_path(path) == expected  # nosec


@pytest.mark.parametrize(
    "path, expected",
    [
        ("/etc/passwd", False),
        ("/root/secrets.txt", False),
        ("/home/appuser/.ssh/id_rsa", False),
        ("/var/log/syslog", False),
        ("/opt/app", False),
        ("/", False),
        ("/app/.env", False),
    ],
)
def test_validate_path_blocked_or_disallowed(
    mock_path_validation: MagicMock, path: str, expected: bool
) -> None:
    """Test that blocked paths or paths outside /tmp are rejected."""
    mock_abspath, mock_realpath = mock_path_validation

    mock_abspath.return_value = path
    mock_realpath.return_value = path

    assert utils_cl.validate_path(path) == expected  # nosec


def test_validate_path_traversal_attack(mock_path_validation: MagicMock) -> None:
    """Test prevention of directory traversal attacks."""
    mock_abspath, mock_realpath = mock_path_validation
    path = "/tmp/../etc/passwd"  # nosec

    mock_abspath.return_value = path
    mock_realpath.return_value = "/etc/passwd"

    assert utils_cl.validate_path(path) is False  # nosec


def test_validate_path_symlink_attack(mock_path_validation: MagicMock) -> None:
    """Test prevention of symlink attacks pointing to blocked files."""
    mock_abspath, mock_realpath = mock_path_validation
    path = "/tmp/symlink_to_shadow"  # nosec

    mock_abspath.return_value = path
    mock_realpath.return_value = "/etc/shadow"

    assert utils_cl.validate_path(path) is False  # nosec


def test_validate_path_macos_private_prefix(mock_path_validation: MagicMock) -> None:
    """Test that /private prefix (common on macOS) is handled."""
    mock_abspath, mock_realpath = mock_path_validation
    path = "/tmp/my_file"  # nosec

    mock_abspath.return_value = path
    mock_realpath.return_value = "/private/tmp/my_file"

    assert utils_cl.validate_path(path) is True  # nosec


def test_validate_path_macos_system_volume_prefix(
    mock_path_validation: MagicMock,
) -> None:
    """Test that /System/Volumes/Data prefix (common on macOS) is handled."""
    mock_abspath, mock_realpath = mock_path_validation
    path = "/tmp/file"  # nosec

    mock_abspath.return_value = path
    mock_realpath.return_value = "/System/Volumes/Data/tmp/file"

    assert utils_cl.validate_path(path) is True  # nosec


def test_validate_path_nonexistent(mock_path_validation: MagicMock) -> None:
    """Test a path that doesn't exist yet (e.g., for mkdir)."""
    mock_abspath, mock_realpath = mock_path_validation
    path = "/tmp/new_dir/new_file"  # nosec

    mock_abspath.return_value = path
    mock_realpath.side_effect = OSError

    assert utils_cl.validate_path(path) is False  # nosec


# --- Test _validate_url ---


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://api.github.com/repos/foo/bar", True),
        ("https://raw.githubusercontent.com/user/repo/file.txt", True),
        ("https://github.com/user/repo", True),
        ("https://litellm.your-org.com/api/test", True),
        ("https://litellm.your-org.com/api/test", True),
        ("https://subdomain.github.com/foo", True),  # Subdomain
    ],
)
def test_validate_url_allowed(url: str, expected: bool) -> None:
    """Test that URLs from allowed domains pass validation."""
    assert utils_cl._validate_url(url) == expected  # nosec


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://evil.com/fake-github.com", False),
        ("https://google.com", False),
        (
            "ftp://api.github.com",
            False,
        ),  # Only https is allowed, regardless of domain
        ("api.github.com", False),  # No scheme, urlparse treats as path
        ("https://not-github.com", False),
    ],
)
def test_validate_url_disallowed(url: str, expected: bool) -> None:
    """Test that URLs from disallowed domains fail validation."""
    assert utils_cl._validate_url(url) == expected  # nosec


# --- Test _validate_dangerous_flags ---


@pytest.mark.parametrize(
    "command, expected",
    [
        (["rm", "-rf", "/tmp/foo"], False),  # nosec
        (["rm", "-fr", "/tmp/foo"], False),  # nosec
        (["rm", "--force", "--recursive", "/tmp/foo"], False),  # nosec
        (["rm", "-f", "/tmp/foo"], True),  # nosec
        (["rmdir", "-rf", "/tmp/foo"], False),  # nosec
        (["find", "/tmp", "-exec", "rm", "{}", ";"], False),
        (["find", "/tmp", "-delete"], False),
        (["sed", "-i", "s/foo/bar/", "/tmp/file.txt"], False),
        (["sed", "--in-place", "s/foo/bar/", "/tmp/file.txt"], False),
        (["rm", "/tmp/foo"], True),  # nosec
        (["find", "/tmp", "-name", "*.py"], True),
        (["sed", "s/foo/bar/", "/tmp/file.txt"], True),
        (["ls", "-l"], True),  # Command not in the map
    ],
)
def test_validate_dangerous_flags(command: list[str], expected: bool) -> None:
    """Test detection of dangerous flags for specific commands."""
    command_name = command[0]
    assert utils_cl._validate_dangerous_flags(command_name, command) == expected  # nosec


# --- Test _validate_file_paths ---


def test_validate_file_paths_allowed() -> None:
    """Test that commands with allowed paths pass."""
    with patch.object(utils_cl, "validate_path") as mock_validate_path:
        mock_validate_path.return_value = True
        command = ["ls", "-l", "/tmp/src"]

        assert utils_cl._validate_file_paths("ls", command) is True  # nosec
        mock_validate_path.assert_called_once_with("/tmp/src")


def test_validate_file_paths_disallowed() -> None:
    """Test that commands with disallowed paths fail."""
    with patch.object(utils_cl, "validate_path") as mock_validate_path:
        mock_validate_path.return_value = False
        command = ["cat", "/etc/passwd"]

        assert utils_cl._validate_file_paths("cat", command) is False  # nosec
        mock_validate_path.assert_called_once_with("/etc/passwd")


def test_validate_file_paths_no_paths() -> None:
    """Test commands that don't take paths (e.g., 'ps')."""
    with patch.object(utils_cl, "validate_path") as mock_validate_path:
        command = ["ps", "aux"]
        assert utils_cl._validate_file_paths("ps", command) is True  # nosec
        mock_validate_path.assert_not_called()


# --- Test _validate_git_commands ---


@pytest.mark.parametrize(
    "command, expected",
    [
        (["git", "push", "--force", "origin", "main"], False),
        (["git", "push", "-f"], False),
        (["git", "pull", "--force"], False),
        (["git", "clean", "-f", "-d", "-x"], False),
        (["git", "push", "origin", "main"], True),
        (["git", "pull"], True),
        # "-d"/"-D" are in the global dangerous-flags list (branch delete
        # shorthand), so they're blocked for every git subcommand, including
        # otherwise-safe ones like `clean`.
        (["git", "clean", "-d", "-x"], False),
        (["git", "clean", "-x"], True),
        (["git", "status"], True),
        (["ls", "-l"], True),  # Not a git command
    ],
)
def test_validate_git_commands(command: list[str], expected: bool) -> None:
    """Test for dangerous git flags like --force."""
    command_name = command[0]
    subcommand = next((part for part in command[1:] if not part.startswith("-")), None)
    assert (
        utils_cl._validate_git_commands(command_name, subcommand, command) == expected
    )  # nosec


# --- Test is_command_safe ---


def test_is_command_safe_allowed_commands() -> None:
    """Test a variety of allowed commands."""
    with (
        patch.object(utils_cl, "validate_path", return_value=True),
        patch.object(utils_cl, "_validate_url", return_value=True),
    ):
        assert utils_cl.is_command_safe(["ls", "-l", "/tmp"]) is True  # nosec
        assert utils_cl.is_command_safe(["git", "status"]) is True  # nosec
        assert utils_cl.is_command_safe(["grep", "foo", "/tmp/file.txt"]) is True  # nosec
        assert utils_cl.is_command_safe(["mkdir", "/tmp/new_dir"]) is True  # nosec


def test_is_command_safe_disallowed_commands() -> None:
    """Test commands that are explicitly not in SAFE_COMMANDS."""
    with (
        patch.object(utils_cl, "validate_path", return_value=True),
        patch.object(utils_cl, "_validate_url", return_value=True),
    ):
        assert utils_cl.is_command_safe([]) is False  # Empty # nosec
        assert utils_cl.is_command_safe(["python", "script.py"]) is False  # nosec
        assert utils_cl.is_command_safe(["node", "index.js"]) is False  # nosec
        assert utils_cl.is_command_safe(["bash", "-c", "echo hello"]) is False  # nosec
        assert utils_cl.is_command_safe(["sudo", "rm", "-rf", "/"]) is False  # nosec
        assert utils_cl.is_command_safe(["reboot"]) is False  # nosec


def test_is_command_safe_disallowed_subcommand() -> None:
    """Test an allowed command with a disallowed subcommand."""
    with patch.object(utils_cl, "validate_path", return_value=True):
        # 'badcmd' is not in the allowed subcommand list for 'git'
        assert utils_cl.is_command_safe(["git", "badcmd"]) is False  # nosec

        # 'status' is allowed
        assert utils_cl.is_command_safe(["git", "status"]) is True  # nosec


def test_is_command_safe_disallowed_path() -> None:
    """Test that a command fails if _validate_file_paths fails."""
    with patch.object(utils_cl, "validate_path") as mock_validate_path:
        mock_validate_path.return_value = False
        assert utils_cl.is_command_safe(["ls", "/some/random/path"]) is False  # nosec
        mock_validate_path.assert_called_with("/some/random/path")


def test_is_command_safe_disallowed_url() -> None:
    """Test that `git clone` fails if _validate_url fails."""
    with (
        patch.object(utils_cl, "validate_path", return_value=True),
        patch.object(utils_cl, "_validate_url") as mock_validate_url,
    ):
        mock_validate_url.return_value = False
        assert (
            utils_cl.is_command_safe(["git", "clone", "https://evil.com/foo/bar"])
            is False
        )  # nosec
        mock_validate_url.assert_called_with("https://evil.com/foo/bar")


def test_is_command_safe_dangerous_flag() -> None:
    """Test that a command fails if _validate_dangerous_flags fails."""
    with patch.object(utils_cl, "validate_path", return_value=True):
        assert utils_cl.is_command_safe(["rm", "-rf", "/tmp/foo"]) is False  # nosec

        # Check that a safe rm command *is* allowed
        assert utils_cl.is_command_safe(["rm", "/tmp/foo"]) is True  # nosec


def test_is_command_safe_dangerous_git_flag() -> None:
    """Test that a command fails if _validate_git_commands fails."""
    with patch.object(utils_cl, "validate_path", return_value=True):
        assert utils_cl.is_command_safe(["git", "push", "--force"]) is False  # nosec

        # Check that a safe git command *is* allowed
        assert utils_cl.is_command_safe(["git", "push"]) is True  # nosec


# --- Test run_command ---
#
# ``run_command`` runs commands inside the code-executor container via
# ``src.tools.executor_client.run_executor_command`` rather than a local
# ``subprocess.run`` call (see ``src/tools/command_line_tmp_only.py``).
# These tests mock that call plus the session-workspace binding it requires.


@pytest.fixture(autouse=True)
def _executor_prerequisites(monkeypatch: pytest.MonkeyPatch) -> None:
    """Satisfy the CODE_EXECUTOR_URL / session-workspace checks run_command requires."""
    monkeypatch.setattr(tools_cl.settings, "CODE_EXECUTOR_URL", "http://executor.test")
    monkeypatch.setattr(tools_cl, "current_session_name", lambda: "test-session")


def test_run_command_success() -> None:
    """Test a successful command execution."""
    command = ["ls", "-l", "/tmp"]
    wd = "/tmp"

    with (
        patch.object(
            tools_cl, "validate_path", return_value=True
        ) as mock_validate_path,
        patch.object(tools_cl, "is_command_safe", return_value=True) as mock_is_safe,
        patch.object(
            tools_cl, "run_executor_command", return_value=("Command output", "", 0)
        ) as mock_run,
    ):
        result = tools_cl.run_command(command, working_directory=wd)

        mock_validate_path.assert_called_once_with(wd)
        mock_is_safe.assert_called_once_with(command)
        cmd_timeout, httpx_timeout = tools_cl.resolve_executor_timeouts(command)
        mock_run.assert_called_once_with(
            session_name="test-session",
            command=command,
            working_directory=wd,
            env_vars={},
            input_text=None,
            timeout=httpx_timeout,
            command_timeout=cmd_timeout,
        )
        assert result == "Command output"  # nosec


def test_run_command_invalid_working_directory() -> None:
    """Test rejection of an invalid working directory."""
    command = ["ls"]
    wd = "/etc"

    with (
        patch.object(
            tools_cl, "validate_path", return_value=False
        ) as mock_validate_path,
        patch.object(tools_cl, "run_executor_command") as mock_run,
    ):
        result = tools_cl.run_command(command, working_directory=wd)

        mock_validate_path.assert_called_once_with(wd)
        mock_run.assert_not_called()
        assert "Error: Working directory" in result  # nosec


def test_run_command_unsafe_command() -> None:
    """Test rejection of an unsafe command."""
    command = ["rm", "-rf", "/"]
    wd = "/tmp"

    with (
        patch.object(
            tools_cl, "validate_path", return_value=True
        ) as mock_validate_path,
        patch.object(tools_cl, "is_command_safe", return_value=False) as mock_is_safe,
        patch.object(tools_cl, "run_executor_command") as mock_run,
    ):
        result = tools_cl.run_command(command, working_directory=wd)

        mock_validate_path.assert_called_once_with(wd)
        mock_is_safe.assert_called_once_with(command)
        mock_run.assert_not_called()
        assert "Error: Command is not allowed" in result  # nosec


def test_run_command_called_process_error() -> None:
    """Test handling of a command that fails (non-zero exit code)."""
    command = ["ls", "nonexistent"]

    with (
        patch.object(tools_cl, "validate_path", return_value=True),
        patch.object(tools_cl, "is_command_safe", return_value=True),
        patch.object(
            tools_cl,
            "run_executor_command",
            return_value=(
                "",
                "ls: cannot access 'nonexistent': No such file or directory",
                1,
            ),
        ),
    ):
        result = tools_cl.run_command(command, working_directory="/tmp")

        assert "Command failed with exit code 1" in result  # nosec
        assert "No such file or directory" in result  # nosec


def test_run_command_file_not_found_error() -> None:
    """Test handling of a command that isn't found."""
    command = ["nonexistentcommand"]

    with (
        patch.object(tools_cl, "validate_path", return_value=True),
        patch.object(tools_cl, "is_command_safe", return_value=True),
        patch.object(
            tools_cl,
            "run_executor_command",
            side_effect=RuntimeError("No such file or directory"),
        ),
    ):
        result = tools_cl.run_command(command, working_directory="/tmp")

        assert "Error: Executor service error" in result  # nosec


def test_run_command_timeout() -> None:
    """Test handling of a command that times out."""
    command = ["sleep", "999"]

    with (
        patch.object(tools_cl, "validate_path", return_value=True),
        patch.object(tools_cl, "is_command_safe", return_value=True),
        patch.object(
            tools_cl,
            "run_executor_command",
            side_effect=httpx.TimeoutException("timed out"),
        ),
    ):
        result = tools_cl.run_command(command, working_directory="/tmp")

        assert "Command timed out" in result  # nosec


def test_run_command_with_input() -> None:
    """Test that stdin input is correctly passed to the executor call."""
    command = ["grep", "hello"]
    input_text = "hello\nworld"

    with (
        patch.object(tools_cl, "validate_path", return_value=True),
        patch.object(tools_cl, "is_command_safe", return_value=True),
        patch.object(
            tools_cl, "run_executor_command", return_value=("hello", "", 0)
        ) as mock_run,
    ):
        result = tools_cl.run_command(
            command, working_directory="/tmp", input_text=input_text
        )

        cmd_timeout, httpx_timeout = tools_cl.resolve_executor_timeouts(command)
        mock_run.assert_called_once_with(
            session_name="test-session",
            command=command,
            working_directory="/tmp",
            env_vars={},
            input_text=input_text,
            timeout=httpx_timeout,
            command_timeout=cmd_timeout,
        )
        assert result == "hello"  # nosec


def test_run_command_grep_no_matches() -> None:
    """Test that grep exit code 1 (no matches) is handled gracefully."""
    command = ["grep", "nonexistent", "/tmp/file.txt"]  # nosec

    with (
        patch.object(tools_cl, "validate_path", return_value=True),
        patch.object(tools_cl, "is_command_safe", return_value=True),
        patch.object(tools_cl, "run_executor_command", return_value=("", "", 1)),
    ):
        result = tools_cl.run_command(command, working_directory="/tmp")  # nosec

        assert "No matches found" in result  # nosec
        assert "Command failed" not in result  # nosec


def test_run_command_grep_no_matches_with_full_path() -> None:
    """Test that grep exit code 1 works with full paths like /bin/grep or /usr/bin/grep."""
    command = ["/usr/bin/grep", "nonexistent", "/tmp/file.txt"]  # nosec

    with (
        patch.object(tools_cl, "validate_path", return_value=True),
        patch.object(tools_cl, "is_command_safe", return_value=True),
        patch.object(tools_cl, "run_executor_command", return_value=("", "", 1)),
    ):
        result = tools_cl.run_command(command, working_directory="/tmp")  # nosec

        assert "No matches found" in result  # nosec
        assert "Command failed" not in result  # nosec
