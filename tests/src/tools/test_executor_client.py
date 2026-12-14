"""Tests for code-executor HTTP client timeouts."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

import src.tools.executor_client as executor_client
from src.tools.executor_client import (
    call_executor_file_op,
    resolve_executor_timeouts,
    run_executor_command,
)


def _patch_sync_post(monkeypatch, fake_post):
    client = MagicMock()
    client.is_closed = False
    client.post.side_effect = fake_post
    monkeypatch.setattr(executor_client, "_get_sync_client", lambda: client)
    return client


def test_resolve_executor_timeouts_default_for_ls(monkeypatch) -> None:
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_DEFAULT_COMMAND_TIMEOUT_SECONDS", 300
    )
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", 900
    )
    cmd_timeout, httpx_timeout = resolve_executor_timeouts(["ls", "/tmp"])
    assert cmd_timeout == 300  # nosec
    assert httpx_timeout.read is None  # nosec


def test_resolve_executor_timeouts_testmu_sdk(monkeypatch) -> None:
    monkeypatch.setattr(
        executor_client.settings,
        "CODE_EXECUTOR_TESTMU_COMMAND_TIMEOUT_SECONDS",
        900,
    )
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", 900
    )
    cmd_timeout, httpx_timeout = resolve_executor_timeouts(
        ["npx", "playwright-node-sdk", "playwright", "test"]
    )
    assert cmd_timeout == 900  # nosec
    assert httpx_timeout.read is None  # nosec


def test_resolve_executor_timeouts_npm_run_build(monkeypatch) -> None:
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_BUILD_COMMAND_TIMEOUT_SECONDS", 1200
    )
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", 3600
    )
    cmd_timeout, httpx_timeout = resolve_executor_timeouts(["npm", "run", "build"])
    assert cmd_timeout == 1200  # nosec
    assert httpx_timeout.read is None  # nosec


def test_resolve_executor_timeouts_npm_path_run_build(monkeypatch) -> None:
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_BUILD_COMMAND_TIMEOUT_SECONDS", 1200
    )
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", 3600
    )
    cmd_timeout, _ = resolve_executor_timeouts(["/usr/bin/npm", "run", "build"])
    assert cmd_timeout == 1200  # nosec


def test_resolve_executor_timeouts_yarn_build_variant(monkeypatch) -> None:
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_BUILD_COMMAND_TIMEOUT_SECONDS", 1200
    )
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", 3600
    )
    cmd_timeout, _ = resolve_executor_timeouts(["yarn", "build:production"])
    assert cmd_timeout == 1200  # nosec


def test_resolve_executor_timeouts_npm_run_dev_is_not_a_build(monkeypatch) -> None:
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_DEFAULT_COMMAND_TIMEOUT_SECONDS", 300
    )
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", 3600
    )
    cmd_timeout, _ = resolve_executor_timeouts(["npm", "run", "dev"])
    assert cmd_timeout == 300  # nosec


def test_run_executor_command_sends_timeout_in_json(
    monkeypatch,
) -> None:
    monkeypatch.setattr(executor_client.settings, "CODE_EXECUTOR_URL", "http://exec")
    monkeypatch.setattr(executor_client.settings, "CODE_EXECUTOR_SECRET", "secret")
    monkeypatch.setattr(
        executor_client.settings,
        "CODE_EXECUTOR_TESTMU_COMMAND_TIMEOUT_SECONDS",
        900,
    )
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", 900
    )

    captured: dict = {}

    def fake_post(url, *, json, headers, timeout):  # noqa: ANN001
        captured["url"] = url
        captured["json"] = json
        captured["timeout"] = timeout
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {"stdout": "ok", "stderr": "", "exit_code": 0}
        return resp

    _patch_sync_post(monkeypatch, fake_post)
    run_executor_command(
        session_name="sess",
        command=["npx", "hyperexecute", "playwright", "test"],
        working_directory="/workspace/exec/sess/home-app",
        env_vars={},
        input_text=None,
    )

    assert captured["json"]["timeout"] == 900  # nosec
    assert captured["timeout"].read is None  # nosec


def test_run_executor_command_default_timeout_for_normal_command(
    monkeypatch,
) -> None:
    monkeypatch.setattr(executor_client.settings, "CODE_EXECUTOR_URL", "http://exec")
    monkeypatch.setattr(executor_client.settings, "CODE_EXECUTOR_SECRET", "secret")
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_DEFAULT_COMMAND_TIMEOUT_SECONDS", 300
    )
    monkeypatch.setattr(
        executor_client.settings, "CODE_EXECUTOR_MAX_COMMAND_TIMEOUT_SECONDS", 900
    )

    captured: dict = {}

    def fake_post(url, *, json, headers, timeout):  # noqa: ANN001
        captured["json"] = json
        captured["timeout"] = timeout
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {"stdout": "", "stderr": "", "exit_code": 0}
        return resp

    _patch_sync_post(monkeypatch, fake_post)
    run_executor_command(
        session_name="sess",
        command=["ls"],
        working_directory=None,
        env_vars={},
        input_text=None,
    )

    assert captured["json"]["timeout"] == 300  # nosec
    assert captured["timeout"].read is None  # nosec


def test_call_executor_file_op_403_names_path_and_hints_secret_mismatch(
    monkeypatch,
) -> None:
    monkeypatch.setattr(executor_client.settings, "CODE_EXECUTOR_URL", "http://exec")
    monkeypatch.setattr(executor_client.settings, "CODE_EXECUTOR_SECRET", "secret")

    def fake_post(url, *, json, headers, timeout):  # noqa: ANN001
        request = httpx.Request("POST", url)
        response = httpx.Response(403, request=request, text="Forbidden")
        resp = MagicMock(wraps=response)
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "403 Forbidden", request=request, response=response
        )
        return resp

    _patch_sync_post(monkeypatch, fake_post)
    result = call_executor_file_op(
        "mkdir", {"session_name": "sess-1", "path": "/workspace/exec/sess-1/dumps"}
    )

    assert "error" in result  # nosec
    assert "files/mkdir" in result["error"]  # nosec
    assert "sess-1" in result["error"]  # nosec
    assert "/workspace/exec/sess-1/dumps" in result["error"]  # nosec
    assert "CODE_EXECUTOR_SECRET mismatch" in result["error"]  # nosec


def test_sync_helpers_reuse_one_client_per_thread(monkeypatch) -> None:
    monkeypatch.setattr(executor_client.settings, "CODE_EXECUTOR_URL", "http://exec")
    monkeypatch.setattr(executor_client.settings, "CODE_EXECUTOR_SECRET", "secret")

    def fake_post(url, *, json, headers, timeout):  # noqa: ANN001
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {
            "stdout": "",
            "stderr": "",
            "exit_code": 0,
            "success": True,
        }
        return resp

    client = _patch_sync_post(monkeypatch, fake_post)
    run_executor_command(
        session_name="sess",
        command=["ls"],
        working_directory=None,
        env_vars={},
        input_text=None,
    )
    call_executor_file_op("list", {"session_name": "sess", "path": "/workspace"})
    assert client.post.call_count == 2  # nosec


def test_run_executor_command_does_not_retry_429(monkeypatch) -> None:
    monkeypatch.setattr(executor_client.settings, "CODE_EXECUTOR_URL", "http://exec")
    monkeypatch.setattr(executor_client.settings, "CODE_EXECUTOR_SECRET", "secret")
    request = httpx.Request("POST", "http://exec/execute")
    busy = httpx.Response(
        429,
        json={"detail": "Executor queue wait exceeded."},
        request=request,
    )

    def fake_post(url, *, json, headers, timeout):  # noqa: ANN001
        return busy

    client = _patch_sync_post(monkeypatch, fake_post)
    with pytest.raises(httpx.HTTPStatusError):
        run_executor_command(
            session_name="sess",
            command=["ls"],
            working_directory=None,
            env_vars={},
            input_text=None,
        )

    assert client.post.call_count == 1  # nosec


def test_get_sync_client_reuses_shared_instance() -> None:
    first = executor_client._get_sync_client()
    assert first is executor_client._get_sync_client()  # nosec
    assert first is executor_client._shared_client  # nosec
