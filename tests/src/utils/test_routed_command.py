"""Tests for routed command execution."""

from __future__ import annotations

import pytest

from src.utils import routed_command as rc
from tests.conftest import restore_attrs, wrap_async_attrs


@pytest.fixture(autouse=True)
def _drive_routed_commands():
    originals = wrap_async_attrs(rc, "run_routed_command", "run_routed_tmp_command")
    yield
    restore_attrs(rc, originals)


def test_parse_success_stdout() -> None:
    result = rc.parse_run_command_output("hello\nworld")
    assert result.returncode == 0  # nosec
    assert result.stdout == "hello\nworld"  # nosec
    assert result.stderr == ""  # nosec


def test_parse_command_failed_exit_code() -> None:
    result = rc.parse_run_command_output(
        "Command failed with exit code 2:\nstderr line"
    )
    assert result.returncode == 2  # nosec
    assert result.stderr == "stderr line"  # nosec


def test_parse_command_failed_negative_exit_code() -> None:
    """SIGTERM (-15) must parse; TestMu SDK kills can surface this way."""
    result = rc.parse_run_command_output(
        "Command failed with exit code -15:\nnpm notice run playwright"
    )
    assert result.returncode == -15  # nosec
    assert "npm notice" in result.stderr  # nosec


def test_parse_command_not_found() -> None:
    result = rc.parse_run_command_output("Command not found: tree")
    assert result.returncode == 127  # nosec


def test_run_routed_command_uses_allowed_paths_run_command(monkeypatch) -> None:
    calls: list[tuple] = []

    def fake_run(command, wd=None, input_text=None, env_vars=None):
        calls.append((command, wd, input_text, env_vars))
        return "ok"

    monkeypatch.setattr(
        "src.tools.command_line_allowed_paths.run_command",
        fake_run,
    )
    result = rc.run_routed_command(["tree", "/tmp"], working_directory="/tmp")
    assert result.returncode == 0  # nosec
    assert result.stdout == "ok"  # nosec
    assert calls == [(["tree", "/tmp"], "/tmp", None, None)]


def test_run_routed_tmp_command_uses_tmp_only_run_command(monkeypatch) -> None:
    calls: list[tuple] = []

    def fake_run(command, wd=None, input_text=None):
        calls.append((command, wd, input_text))
        return "tmp-ok"

    monkeypatch.setattr(
        "src.tools.command_line_tmp_only.run_command",
        fake_run,
    )
    result = rc.run_routed_tmp_command(
        ["bs-node-test-suite", "."], working_directory="/tmp/x"
    )
    assert result.returncode == 0  # nosec
    assert calls == [(["bs-node-test-suite", "."], "/tmp/x", None)]


def test_run_routed_command_hub_ci_keeps_executor_routing(monkeypatch) -> None:
    """Hub CI must not rebind allowed-path run_command onto a local subprocess."""
    import src.tools.command_line_allowed_paths as allowed_cl
    import src.utils.ci_shell_routing as csr

    monkeypatch.setenv("CODE_REVIEWER_CI_MODE", "true")
    csr.apply_ci_shell_routing()

    def fake_run(command, wd=None, input_text=None, env_vars=None):
        return "executor-output"

    monkeypatch.setattr(allowed_cl, "run_command", fake_run)
    result = rc.run_routed_command(["echo", "hi"])
    assert result.returncode == 0  # nosec
    assert result.stdout == "executor-output"  # nosec
