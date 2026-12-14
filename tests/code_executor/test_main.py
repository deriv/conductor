"""Tests for the code_executor FastAPI service."""

import asyncio
import base64
import os
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from code_executor import main

# The executor fails closed on an unset secret (security review 2026-11-19), so
# these tests configure a real one and authenticate like any other caller.
_TEST_SECRET = "test-executor-secret"  # nosec B105 - test fixture, not a credential


def test_executor_env_injects_testmu_sdk_aliases_from_own_env(monkeypatch) -> None:
    monkeypatch.setattr(
        main,
        "_OWN_ENV",
        {
            "PATH": "/usr/bin",
            "TESTMU_USERNAME": "testmu-user",
            "TESTMU_ACCESS_KEY": "testmu-key",
        },
    )

    env = main._executor_env(
        ["npx", "playwright-node-sdk"],
        {"LT_ACCESS_KEY": "caller-key", "BASE_URL": "https://example.com"},
    )

    assert env["LT_USERNAME"] == "testmu-user"  # nosec
    assert env["LT_ACCESS_KEY"] == "testmu-key"  # nosec
    assert env["LAMBDATEST_USERNAME"] == "testmu-user"  # nosec
    assert env["LAMBDATEST_ACCESS_KEY"] == "testmu-key"  # nosec
    assert env["BASE_URL"] == "https://example.com"  # nosec


def test_binary_file_round_trip_and_stat(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})
    path = Path(main._workspace_root("test-session")) / "repo" / "baseline.png"
    content = b"\x89PNG\r\n\x1a\n\x00binary\xff"

    write_response = client.post(
        "/files/write_binary",
        json={
            "session_name": "test-session",
            "path": str(path),
            "content_base64": base64.b64encode(content).decode("ascii"),
        },
    )
    stat_response = client.post(
        "/files/stat",
        json={"session_name": "test-session", "path": str(path)},
    )
    read_response = client.post(
        "/files/read_binary",
        json={"session_name": "test-session", "path": str(path)},
    )

    assert write_response.json()["size"] == len(content)  # nosec
    assert stat_response.json() == {  # nosec
        "exists": True,
        "is_file": True,
        "is_dir": False,
        "size": len(content),
    }
    assert base64.b64decode(read_response.json()["content_base64"]) == content  # nosec


def test_files_read_binary_file_returns_actionable_error(
    tmp_path: Path, monkeypatch
) -> None:
    """/files/read must not dump a raw UnicodeDecodeError for binary files.

    Regression: reading a Playwright PNG screenshot surfaced
    "'utf-8' codec can't decode byte 0x89" and the caller misreported the
    existing file as not found.
    """
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})
    path = Path(main._workspace_root("test-session")) / "test-failed-1.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    response = client.post(
        "/files/read",
        json={"session_name": "test-session", "path": str(path)},
    )

    assert response.status_code == 200  # nosec
    error = response.json()["error"]
    assert "not valid UTF-8" in error  # nosec
    assert "binary/media" in error  # nosec


def test_binary_write_rejects_invalid_base64(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})
    path = Path(main._workspace_root("test-session")) / "baseline.png"

    response = client.post(
        "/files/write_binary",
        json={
            "session_name": "test-session",
            "path": str(path),
            "content_base64": "not base64!",
        },
    )

    assert "valid base64" in response.json()["error"]  # nosec
    assert not path.exists()  # nosec


def test_execute_creates_missing_working_directory(tmp_path: Path, monkeypatch) -> None:
    """POST /execute must auto-create a not-yet-existing working_directory instead
    of letting subprocess.run raise FileNotFoundError (which used to be
    misreported as "Command not found: git", masking the real bug)."""
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    ws_root = main._workspace_root("test-session")
    nested_dir = str(Path(ws_root) / "github_tools_abc123")
    assert not Path(nested_dir).exists()  # nosec

    response = client.post(
        "/execute",
        json={
            "session_name": "test-session",
            "command": ["pwd"],
            "working_directory": nested_dir,
        },
    )

    assert response.status_code == 200  # nosec
    body = response.json()
    assert body["exit_code"] == 0  # nosec
    assert body["stdout"].strip() == nested_dir  # nosec
    assert Path(nested_dir).is_dir()  # nosec


def test_execute_missing_executable_reports_command_not_found(
    tmp_path: Path, monkeypatch
) -> None:
    """A genuinely missing executable still surfaces as exit_code 127, now that
    a missing working_directory can no longer masquerade as this error."""
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    response = client.post(
        "/execute",
        json={
            "session_name": "test-session",
            "command": ["this-binary-does-not-exist-anywhere"],
        },
    )

    assert response.status_code == 200  # nosec
    body = response.json()
    assert body["exit_code"] == 127  # nosec
    assert "Command not found" in body["stderr"]  # nosec


def test_execute_clamps_timeout_to_max_from_env(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    monkeypatch.setattr(main, "_MAX_COMMAND_TIMEOUT_SECONDS", 900)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    captured: dict = {}

    class _FakeProc:
        returncode = 0

        async def communicate(self, input=None):  # noqa: A002
            return b"", b""

    async def _fake_exec(*_a, **_k):
        return _FakeProc()

    async def _fake_wait_for(aw, timeout=None):
        captured["timeout"] = timeout
        return await aw

    monkeypatch.setattr(main.asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(main.asyncio, "wait_for", _fake_wait_for)

    response = client.post(
        "/execute",
        json={
            "session_name": "test-session",
            "command": ["echo", "hi"],
            "timeout": 99999,
        },
    )

    assert response.status_code == 200  # nosec
    assert captured["timeout"] == 900  # nosec


def test_execute_timeout_preserves_partial_output(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    class _FakeProc:
        returncode = None
        pid = 4242
        _calls = 0

        async def communicate(self, input=None):  # noqa: A002
            self._calls += 1
            if self._calls == 1:
                raise TimeoutError
            return b"playwright stdout partial\n", b"npm notice partial\n"

    killed: list = []

    async def _fake_exec(*_a, **_k):
        return _FakeProc()

    async def _kill(proc) -> None:
        killed.append(proc)

    monkeypatch.setattr(main.asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(main, "_kill_asyncio_subprocess", _kill)

    response = client.post(
        "/execute",
        json={
            "session_name": "test-session",
            "command": ["npx", "hyperexecute", "playwright", "test"],
            "timeout": 5,
        },
    )

    assert response.status_code == 200  # nosec
    body = response.json()
    assert body["exit_code"] == 124  # nosec
    assert "playwright stdout partial" in body["stdout"]  # nosec
    assert "npm notice partial" in body["stderr"]  # nosec
    assert "Command timed out after 5s" in body["stderr"]  # nosec
    assert len(killed) == 1  # nosec — the timed-out process must be reaped


def test_execute_timeout_kills_forked_grandchild(tmp_path: Path, monkeypatch) -> None:
    """Regression test for the stale-dev-server bug: a timed-out `npm run dev`
    forks its real server (e.g. node/vite) into the same process group. Only
    killing the top-level pid (the old behavior) orphans that server instead
    of stopping it, and the agent has no allowlisted `kill`/`pkill` to clean
    it up afterwards. `_terminate_process` must take the whole group down."""
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    pid_file = tmp_path / "child.pid"
    # Background a long sleep (stand-in for the dev server npm forks), then
    # keep running so the request actually hits the timeout.
    script = f"sleep 30 & echo $! > {pid_file}; sleep 30"

    response = client.post(
        "/execute",
        json={
            "session_name": "test-session",
            "command": ["bash", "-c", script],
            "timeout": 1,
        },
    )

    assert response.status_code == 200  # nosec
    assert response.json()["exit_code"] == 124  # nosec

    for _ in range(50):
        if pid_file.exists():
            break
        time.sleep(0.05)
    child_pid = int(pid_file.read_text().strip())

    for _ in range(50):
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        raise AssertionError(
            "forked child process outlived the timed-out parent (stale server bug)"
        )


def _reset_processes() -> None:
    main._PROCESSES.clear()


def _sleepy_process_command(seconds: float = 5.0) -> list[str]:
    return [
        "python3",
        "-c",
        f"import time; print('tick', flush=True); time.sleep({seconds})",
    ]


def test_process_start_status_stop_lifecycle(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    _reset_processes()
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    start_response = client.post(
        "/process/start",
        json={
            "session_name": "test-session",
            "name": "dev-server",
            "command": _sleepy_process_command(),
        },
    )
    assert start_response.status_code == 200  # nosec
    start_body = start_response.json()
    pid = start_body["pid"]
    assert pid > 0  # nosec
    assert Path(start_body["log_path"]).exists()  # nosec

    # give the child a moment to flush its first line of output
    for _ in range(50):
        if os.path.getsize(start_body["log_path"]) > 0:
            break
        time.sleep(0.05)

    status_response = client.post(
        "/process/status", json={"session_name": "test-session", "name": "dev-server"}
    )
    assert status_response.status_code == 200  # nosec
    status_body = status_response.json()
    assert status_body["running"] is True  # nosec
    assert status_body["pid"] == pid  # nosec
    assert "tick" in status_body["log_tail"]  # nosec

    stop_response = client.post(
        "/process/stop", json={"session_name": "test-session", "name": "dev-server"}
    )
    assert stop_response.status_code == 200  # nosec
    stop_body = stop_response.json()
    assert stop_body["stopped"] is True  # nosec
    assert "tick" in stop_body["log_tail"]  # nosec

    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("process was not terminated by /process/stop")

    stopped_again = client.post(
        "/process/stop", json={"session_name": "test-session", "name": "dev-server"}
    )
    assert stopped_again.json()["stopped"] is False  # nosec

    _reset_processes()


def test_process_start_does_not_hold_lock_during_popen(
    tmp_path: Path, monkeypatch
) -> None:
    """subprocess.Popen/log-file setup must run outside _PROCESSES_LOCK, so a
    slow-to-start process in one session doesn't block /process/status calls
    for an unrelated session."""
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    _reset_processes()
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    popen_started = threading.Event()
    release_popen = threading.Event()

    class _SlowFakeProc:
        pid = 424242

        def poll(self):
            return None

    def _slow_popen(*args, **kwargs):  # noqa: ARG001
        popen_started.set()
        release_popen.wait(timeout=5)
        return _SlowFakeProc()

    monkeypatch.setattr(main.subprocess, "Popen", _slow_popen)

    thread = threading.Thread(
        target=lambda: client.post(
            "/process/start",
            json={
                "session_name": "slow-session",
                "name": "dev-server",
                "command": ["echo", "hi"],
            },
        )
    )
    thread.start()
    try:
        assert popen_started.wait(timeout=5)  # nosec — inside the fake Popen now

        status_response = client.post(
            "/process/status",
            json={"session_name": "other-session", "name": "unrelated"},
        )
        assert status_response.status_code == 200  # nosec
        assert status_response.json()["running"] is False  # nosec
    finally:
        release_popen.set()
        thread.join(timeout=5)
        _reset_processes()


def test_process_status_for_unknown_name_reports_not_running(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    _reset_processes()
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    response = client.post(
        "/process/status", json={"session_name": "test-session", "name": "nope"}
    )
    assert response.status_code == 200  # nosec
    assert response.json() == {
        "running": False,
        "pid": None,
        "exit_code": None,
        "log_tail": "",
    }  # nosec


def test_process_start_rejects_duplicate_name_while_running(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    _reset_processes()
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    payload = {
        "session_name": "test-session",
        "name": "dev-server",
        "command": _sleepy_process_command(),
    }
    first = client.post("/process/start", json=payload)
    assert first.status_code == 200  # nosec

    second = client.post("/process/start", json=payload)
    assert second.status_code == 409  # nosec
    assert "already running" in second.json()["detail"]  # nosec

    client.post(
        "/process/stop", json={"session_name": "test-session", "name": "dev-server"}
    )
    _reset_processes()


def test_process_start_enforces_per_session_cap(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    monkeypatch.setattr(main, "_MAX_PROCESSES_PER_SESSION", 2)
    _reset_processes()
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    started_names = []
    for i in range(2):
        name = f"proc-{i}"
        response = client.post(
            "/process/start",
            json={
                "session_name": "test-session",
                "name": name,
                "command": _sleepy_process_command(),
            },
        )
        assert response.status_code == 200  # nosec
        started_names.append(name)

    over_cap = client.post(
        "/process/start",
        json={
            "session_name": "test-session",
            "name": "proc-2",
            "command": _sleepy_process_command(),
        },
    )
    assert over_cap.status_code == 429  # nosec

    for name in started_names:
        client.post(
            "/process/stop", json={"session_name": "test-session", "name": name}
        )
    _reset_processes()


def test_reap_idle_workspaces_kills_tracked_processes(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    _reset_processes()
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    start_response = client.post(
        "/process/start",
        json={
            "session_name": "idle-session",
            "name": "dev-server",
            "command": _sleepy_process_command(),
        },
    )
    pid = start_response.json()["pid"]

    # Backdate the workspace dir so the reaper treats it as idle.
    ws_root = main._workspace_root("idle-session")
    old = time.time() - 999_999
    os.utime(ws_root, (old, old))

    main._reap_idle_workspaces(ttl_seconds=60)

    assert ("idle-session", "dev-server") not in main._PROCESSES  # nosec
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("reaper did not terminate the tracked process")

    _reset_processes()


def test_execute_working_directory_that_is_a_file_returns_clean_error(
    tmp_path: Path, monkeypatch
) -> None:
    """Regression test: callers sometimes pass a *file* path as
    working_directory (e.g. .../tests/e2e/acceptance-journeys.spec.ts).
    os.makedirs(exist_ok=True) only tolerates existing directories, so this
    used to escape the endpoint as an unhandled FileExistsError (500 + ASGI
    exception spam). It must now return a clean exit_code=126 response."""
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    ws_root = Path(main._workspace_root("test-session"))
    file_path = (
        ws_root / "example-web-app" / "tests" / "e2e" / "acceptance-journeys.spec.ts"
    )
    file_path.parent.mkdir(parents=True)
    file_path.write_text("// spec")

    response = client.post(
        "/execute",
        json={
            "session_name": "test-session",
            "command": ["pwd"],
            "working_directory": str(file_path),
        },
    )

    assert response.status_code == 200  # nosec
    body = response.json()
    assert body["exit_code"] == 126  # nosec
    assert "not a directory" in body["stderr"]  # nosec


def test_execute_working_directory_below_a_file_returns_clean_error(
    tmp_path: Path, monkeypatch
) -> None:
    """Same bug, one level down: an intermediate path component is a regular
    file, so makedirs raises NotADirectoryError instead of FileExistsError."""
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    ws_root = Path(main._workspace_root("test-session"))
    blocker = ws_root / "package.json"
    ws_root.mkdir(parents=True)
    blocker.write_text("{}")

    response = client.post(
        "/execute",
        json={
            "session_name": "test-session",
            "command": ["pwd"],
            "working_directory": str(blocker / "nested"),
        },
    )

    assert response.status_code == 200  # nosec
    body = response.json()
    assert body["exit_code"] == 126  # nosec
    assert body["stderr"]  # nosec


def test_process_start_working_directory_that_is_a_file_returns_400(
    tmp_path: Path, monkeypatch
) -> None:
    """/process/start shares the same cwd-creation code path; a file path must
    be a clean 400 rather than an unhandled FileExistsError."""
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    _reset_processes()
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})

    ws_root = Path(main._workspace_root("test-session"))
    file_path = ws_root / "MorePage.tsx"
    ws_root.mkdir(parents=True)
    file_path.write_text("// page")

    response = client.post(
        "/process/start",
        json={
            "session_name": "test-session",
            "name": "dev-server",
            "command": _sleepy_process_command(),
            "working_directory": str(file_path),
        },
    )

    assert response.status_code == 400  # nosec
    assert "not a directory" in response.json()["detail"]  # nosec
    _reset_processes()


@pytest.mark.asyncio
async def test_files_read_completes_while_execute_is_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/execute`` must not starve ``/files/read`` on FastAPI's sync threadpool."""
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    path = Path(main._workspace_root("sess")) / "hello.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("hi")

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"X-Executor-Secret": _TEST_SECRET},
    ) as client:
        execute_task = asyncio.create_task(
            client.post(
                "/execute",
                json={
                    "session_name": "sess",
                    "command": ["sleep", "2"],
                    "timeout": 5,
                },
            )
        )
        await asyncio.sleep(0.2)
        started = time.monotonic()
        read = await client.post(
            "/files/read",
            json={"session_name": "sess", "path": str(path)},
        )
        elapsed = time.monotonic() - started
        execute = await execute_task

    assert read.status_code == 200  # nosec
    assert read.json()["content"] == "hi"  # nosec
    assert elapsed < 1.0, elapsed  # nosec
    assert execute.status_code == 200  # nosec
    assert execute.json()["exit_code"] == 0  # nosec


@pytest.mark.asyncio
async def test_execute_queues_when_slots_full_without_starting_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The N+1st /execute waits for a slot instead of forking or 429ing."""
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    monkeypatch.setattr(main, "_EXECUTE_SLOTS", asyncio.Semaphore(1))

    started: list[str] = []
    orig = asyncio.create_subprocess_exec

    async def _counting(*args: object, **kwargs: object):
        started.append(str(args[0]) if args else "")
        return await orig(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _counting)

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
        timeout=15,
        headers={"X-Executor-Secret": _TEST_SECRET},
    ) as client:
        first_task = asyncio.create_task(
            client.post(
                "/execute",
                json={
                    "session_name": "sess",
                    "command": ["sleep", "2"],
                    "timeout": 5,
                },
            )
        )
        await asyncio.sleep(0.3)
        assert started == ["sleep"]  # nosec
        second_task = asyncio.create_task(
            client.post(
                "/execute",
                json={
                    "session_name": "sess",
                    "command": ["sleep", "1"],
                    "timeout": 5,
                },
            )
        )
        health = await client.get("/health")
        first = await first_task
        second = await second_task

    assert health.status_code == 200  # nosec
    assert health.json() == {"status": "ok"}  # nosec
    assert first.status_code == 200  # nosec
    assert first.json()["exit_code"] == 0  # nosec
    assert second.status_code == 200  # nosec
    assert second.json()["exit_code"] == 0  # nosec
    assert started == ["sleep", "sleep"]  # nosec


def test_health_handler_is_async() -> None:
    assert asyncio.iscoroutinefunction(main.health)  # nosec


def test_execute_rejected_when_draining(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(main, "_WORKSPACE_PATH", str(tmp_path))
    monkeypatch.setattr(main, "_SECRET", _TEST_SECRET)
    monkeypatch.setattr(main, "_draining", True)
    client = TestClient(main.app, headers={"X-Executor-Secret": _TEST_SECRET})
    resp = client.post(
        "/execute",
        json={"session_name": "sess", "command": ["true"], "timeout": 5},
    )
    assert resp.status_code == 503  # nosec
    health = client.get("/health")
    assert health.json()["status"] == "draining"  # nosec
