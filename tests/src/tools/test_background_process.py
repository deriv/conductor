"""Tests for src.tools.background_process (dev-server style long-lived tools)."""

from __future__ import annotations

from unittest.mock import patch

from src.tools import background_process as bp
from src.tools.authz import AgentAuthorizationError
from src.utils import session_workspace as sw


def _bind_session(session_name: str, workspace: str):
    return sw._session_ctx.set((session_name, workspace))


def test_start_background_process_success(tmp_path) -> None:
    ws = tmp_path / "exec" / "sess-1"
    ws.mkdir(parents=True)
    token = _bind_session("sess-1", str(ws))

    with (
        patch.object(bp, "is_command_safe", return_value=True),
        patch.object(
            bp,
            "call_executor_process_op",
            return_value={
                "pid": 4242,
                "log_path": "/workspace/exec/sess-1/.process-logs/dev-server.log",
            },
        ) as mock_op,
    ):
        try:
            result = bp.start_background_process(
                ["python3", "-m", "http.server", "8000"]
            )
        finally:
            sw._session_ctx.reset(token)

    assert "Started background process 'dev-server' (pid 4242)" in result  # nosec
    assert "http://code-executor:<port>" in result  # nosec — not localhost
    assert "NOT http://localhost:<port>" in result  # nosec
    mock_op.assert_called_once()
    call_args = mock_op.call_args
    assert call_args.args[0] == "start"  # nosec
    payload = call_args.args[1]
    assert payload["session_name"] == "sess-1"  # nosec
    assert payload["name"] == "dev-server"  # nosec
    assert payload["command"] == ["python3", "-m", "http.server", "8000"]  # nosec


def test_start_background_process_forwards_env_vars(tmp_path) -> None:
    ws = tmp_path / "exec" / "sess-env"
    ws.mkdir(parents=True)
    token = _bind_session("sess-env", str(ws))

    with (
        patch.object(bp, "is_command_safe", return_value=True),
        patch.object(
            bp,
            "call_executor_process_op",
            return_value={"pid": 1, "log_path": "/tmp/x.log"},
        ) as mock_op,
    ):
        try:
            bp.start_background_process(
                ["npm", "run", "dev"], env_vars={"PORT": "3000"}
            )
        finally:
            sw._session_ctx.reset(token)

    payload = mock_op.call_args.args[1]
    assert payload["env_vars"] == {"PORT": "3000"}  # nosec


def test_start_background_process_rejects_secret_looking_env_var(
    tmp_path,
) -> None:
    ws = tmp_path / "exec" / "sess-env2"
    ws.mkdir(parents=True)
    token = _bind_session("sess-env2", str(ws))

    with patch.object(bp, "is_command_safe", return_value=True):
        with patch.object(bp, "call_executor_process_op") as mock_op:
            try:
                result = bp.start_background_process(
                    ["npm", "run", "dev"], env_vars={"OPENAI_API_KEY": "sk-x"}
                )
            finally:
                sw._session_ctx.reset(token)

    assert "looks like a secret" in result  # nosec
    mock_op.assert_not_called()


def test_start_background_process_rejects_unsafe_command() -> None:
    with patch.object(bp, "is_command_safe", return_value=False):
        with patch.object(bp, "call_executor_process_op") as mock_op:
            result = bp.start_background_process(["rm", "-rf", "/"])

    assert result.startswith("Error: Command is not allowed")  # nosec
    mock_op.assert_not_called()


def test_start_background_process_requires_session() -> None:
    assert sw.current_session_name() is None  # nosec — no session bound in this test

    with patch.object(bp, "is_command_safe", return_value=True):
        with patch.object(bp, "call_executor_process_op") as mock_op:
            result = bp.start_background_process(["python3", "-m", "http.server"])

    assert "No session workspace is bound" in result  # nosec
    mock_op.assert_not_called()


def test_start_background_process_denies_without_write_access(tmp_path) -> None:
    """npm is a WRITE_COMMANDS entry, so starting it must go through check_write_access."""
    ws = tmp_path / "exec" / "sess-2"
    ws.mkdir(parents=True)
    token = _bind_session("sess-2", str(ws))

    with (
        patch.object(bp, "is_command_safe", return_value=True),
        patch.object(
            bp,
            "check_write_access",
            side_effect=AgentAuthorizationError("no write access"),
        ),
        patch.object(bp, "call_executor_process_op") as mock_op,
    ):
        try:
            result = bp.start_background_process(["npm", "run", "dev"])
        finally:
            sw._session_ctx.reset(token)

    assert "Error: no write access" in result  # nosec
    mock_op.assert_not_called()


def test_start_background_process_rejects_bad_working_directory(tmp_path) -> None:
    ws = tmp_path / "exec" / "sess-3"
    ws.mkdir(parents=True)
    token = _bind_session("sess-3", str(ws))

    with patch.object(bp, "validate_path", return_value=False):
        with patch.object(bp, "call_executor_process_op") as mock_op:
            try:
                result = bp.start_background_process(
                    ["python3", "-m", "http.server"], working_directory="/etc"
                )
            finally:
                sw._session_ctx.reset(token)

    assert "is not allowed" in result  # nosec
    mock_op.assert_not_called()


def test_background_process_status_running(tmp_path) -> None:
    ws = tmp_path / "exec" / "sess-4"
    ws.mkdir(parents=True)
    token = _bind_session("sess-4", str(ws))

    with patch.object(
        bp,
        "call_executor_process_op",
        return_value={
            "running": True,
            "pid": 99,
            "exit_code": None,
            "log_tail": "hello\n",
        },
    ):
        try:
            result = bp.background_process_status()
        finally:
            sw._session_ctx.reset(token)

    assert "is running (pid 99)" in result  # nosec
    assert "hello" in result  # nosec
    assert "http://code-executor:<port>" in result  # nosec — not localhost


def test_background_process_status_exited(tmp_path) -> None:
    ws = tmp_path / "exec" / "sess-5"
    ws.mkdir(parents=True)
    token = _bind_session("sess-5", str(ws))

    with patch.object(
        bp,
        "call_executor_process_op",
        return_value={
            "running": False,
            "pid": 99,
            "exit_code": 1,
            "log_tail": "boom\n",
        },
    ):
        try:
            result = bp.background_process_status()
        finally:
            sw._session_ctx.reset(token)

    assert "has exited (pid 99, exit code 1)" in result  # nosec


def test_background_process_status_unknown_name(tmp_path) -> None:
    ws = tmp_path / "exec" / "sess-6"
    ws.mkdir(parents=True)
    token = _bind_session("sess-6", str(ws))

    with patch.object(
        bp,
        "call_executor_process_op",
        return_value={"running": False, "pid": None, "exit_code": None, "log_tail": ""},
    ):
        try:
            result = bp.background_process_status(name="ghost")
        finally:
            sw._session_ctx.reset(token)

    assert "No process named 'ghost' is tracked" in result  # nosec


def test_stop_background_process_success(tmp_path) -> None:
    ws = tmp_path / "exec" / "sess-7"
    ws.mkdir(parents=True)
    token = _bind_session("sess-7", str(ws))

    with patch.object(
        bp,
        "call_executor_process_op",
        return_value={"stopped": True, "log_tail": "bye\n"},
    ):
        try:
            result = bp.stop_background_process()
        finally:
            sw._session_ctx.reset(token)

    assert "Stopped process 'dev-server'" in result  # nosec
    assert "bye" in result  # nosec


def test_stop_background_process_not_running(tmp_path) -> None:
    ws = tmp_path / "exec" / "sess-8"
    ws.mkdir(parents=True)
    token = _bind_session("sess-8", str(ws))

    with patch.object(
        bp, "call_executor_process_op", return_value={"stopped": False, "log_tail": ""}
    ):
        try:
            result = bp.stop_background_process()
        finally:
            sw._session_ctx.reset(token)

    assert "was running for this session" in result  # nosec
