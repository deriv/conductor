"""Tests for reviewer command_line_strict executor routing."""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest

from src.tools import command_line_strict as clt
from src.utils import session_workspace as sw
from tests.conftest import restore_attrs, wrap_async_attrs


@pytest.fixture(autouse=True)
def _drive_run_command():
    originals = wrap_async_attrs(clt, "run_command")
    yield
    restore_attrs(clt, originals)


def test_run_command_rejects_command_passed_as_a_string() -> None:
    """A stringified command (e.g. a mis-serialized tool call) must be rejected

    outright, not silently iterated character-by-character by downstream
    sanitization/validation.
    """
    out = clt.run_command('["git", "show", "abc123:."]')  # type: ignore[arg-type]
    assert out.startswith("Error: 'command' must be a list of strings")  # nosec


def test_run_command_errors_without_executor_on_conductor_server(tmp_path) -> None:
    """Without CODE_EXECUTOR_URL, commands must not silently run locally."""
    ws = tmp_path / "exec" / "prod-sess"
    ws.mkdir(parents=True)
    token = sw._session_ctx.set(("prod-sess", str(ws)))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", ""),
        patch.object(clt, "is_command_safe", return_value=True),
        patch.object(clt, "validate_path", return_value=True),
    ):
        try:
            out = clt.run_command(["git", "status"], working_directory=str(ws))
        finally:
            sw._session_ctx.reset(token)

    assert "CODE_EXECUTOR_URL is not configured" in out  # nosec


def test_run_command_uses_executor_when_configured(tmp_path) -> None:
    """CODE_EXECUTOR_URL set → HTTP executor only."""
    ws = tmp_path / "exec" / "prod-sess"
    ws.mkdir(parents=True)

    token = sw._session_ctx.set(("prod-sess", str(ws)))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(
            clt,
            "run_executor_command",
            return_value=("ok", "", 0),
        ) as mock_executor,
        patch.object(clt, "is_command_safe", return_value=True),
        patch.object(clt, "validate_path", return_value=True),
    ):
        try:
            out = clt.run_command(["git", "status"], working_directory=str(ws))
        finally:
            sw._session_ctx.reset(token)

    assert out == "ok"  # nosec
    mock_executor.assert_called_once()  # nosec


def test_run_command_timeout_returns_to_agent(tmp_path) -> None:
    """Executor HTTP timeout must surface as a command timeout string."""
    ws = tmp_path / "exec" / "prod-sess"
    ws.mkdir(parents=True)
    token = sw._session_ctx.set(("prod-sess", str(ws)))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt, "resolve_executor_timeouts", return_value=(1, 11.0)),
        patch.object(
            clt, "run_executor_command", side_effect=httpx.TimeoutException("timed out")
        ),
        patch.object(clt, "is_command_safe", return_value=True),
        patch.object(clt, "validate_path", return_value=True),
    ):
        try:
            out = clt.run_command(["sleep", "30"])
        finally:
            sw._session_ctx.reset(token)

    assert out.startswith("Command timed out")  # nosec


def test_run_command_build_uses_build_timeout(tmp_path) -> None:
    """Production builds pass the shared build-command timeout to the executor."""
    ws = tmp_path / "exec" / "prod-sess"
    repo = ws / "repo"
    repo.mkdir(parents=True)

    token = sw._session_ctx.set(("prod-sess", str(ws)))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt.settings, "CODE_EXECUTOR_BUILD_COMMAND_TIMEOUT_SECONDS", 1200),
        patch.object(clt.settings, "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", 3600),
        patch.object(
            clt, "run_executor_command", return_value=("built", "", 0)
        ) as mock_executor,
        patch.object(clt, "is_command_safe", return_value=True),
        patch.object(clt, "validate_path", return_value=True),
    ):
        try:
            out = clt.run_command(["npm", "run", "build"], working_directory=str(repo))
        finally:
            sw._session_ctx.reset(token)

    assert out == "built"  # nosec
    assert mock_executor.call_args.kwargs["command_timeout"] == 1200  # nosec


def test_run_command_unwraps_bash_cd_build(tmp_path) -> None:
    """Unwraps a safe cd-and-build chain before executor validation/execution."""
    ws = tmp_path / "exec" / "prod-sess"
    repo = ws / "repo"
    repo.mkdir(parents=True)

    token = sw._session_ctx.set(("prod-sess", str(ws)))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt.settings, "CODE_EXECUTOR_BUILD_COMMAND_TIMEOUT_SECONDS", 1200),
        patch.object(clt.settings, "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", 3600),
        patch.object(
            clt, "run_executor_command", return_value=("built", "", 0)
        ) as mock_executor,
        patch.object(clt, "validate_path", return_value=True),
    ):
        try:
            out = clt.run_command(["bash", "-c", f"cd {repo} && npm run build"])
        finally:
            sw._session_ctx.reset(token)

    assert out == "built"  # nosec
    assert mock_executor.call_args.kwargs["command"] == ["npm", "run", "build"]  # nosec
    assert mock_executor.call_args.kwargs["working_directory"] == str(repo)  # nosec
    assert mock_executor.call_args.kwargs["command_timeout"] == 1200  # nosec


def test_run_command_rejects_unsafe_bash() -> None:
    """General shell execution remains outside the strict command allowlist."""
    out = clt.run_command(["bash", "-c", "npm run build; echo unsafe"])
    assert out == "Error: Command is not allowed or failed security validation."  # nosec


def test_run_command_rg_no_matches_is_not_a_failure(tmp_path) -> None:
    """rg exit 1 means no matches, same as grep — do not surface Command failed."""
    ws = tmp_path / "exec" / "prod-sess"
    ws.mkdir(parents=True)

    token = sw._session_ctx.set(("prod-sess", str(ws)))
    with (
        patch.object(clt.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"),
        patch.object(clt, "run_executor_command", return_value=("", "", 1)),
        patch.object(clt, "is_command_safe", return_value=True),
        patch.object(clt, "validate_path", return_value=True),
    ):
        try:
            out = clt.run_command(
                ["rg", "-n", 'data-testid="home-page"'],
                working_directory=str(ws),
            )
        finally:
            sw._session_ctx.reset(token)

    assert "No matches found" in out  # nosec
    assert "Command failed" not in out  # nosec
