"""Tests for agent-facing failed-command formatting."""

from src.tools.executor_client import format_failed_command_output


def test_includes_stdout_when_stderr_is_npm_noise() -> None:
    """Playwright often prints the real error on stdout; npm only notices on stderr."""
    out = format_failed_command_output(
        1,
        "Error: expect(locator).toBeVisible() failed\n",
        "npm notice run hyperexecute\n",
    )
    assert "exit code 1" in out  # nosec
    assert "toBeVisible" in out  # nosec
    assert "npm notice" in out  # nosec


def test_empty_streams_get_placeholder() -> None:
    out = format_failed_command_output(-15, "", "")
    assert "exit code -15" in out  # nosec
    assert "(no stdout/stderr captured)" in out  # nosec
