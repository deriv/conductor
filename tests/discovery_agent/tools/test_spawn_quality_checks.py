"""Spawn tool validates args, queues a 4th worker, and never invents a pass."""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from discovery_agent.tools import spawn_quality_checks as spawn_mod


@pytest.fixture(autouse=True)
def _reset_spawn_runtime() -> None:
    spawn_mod.reset_spawn_runtime()
    yield
    spawn_mod.reset_spawn_runtime()


def _clone(tmp_path):
    clone = tmp_path / "quality-automation"
    clone.mkdir()
    return clone


def test_pack_prefix_domains_are_canonicalized(tmp_path) -> None:
    error = spawn_mod.validate_spawn_args(
        run_id="r1",
        isolation_group="W1",
        domains="USAB,VIS,RESP,A11Y,SEO",
        starting_url="https://example.com",
        clone_path=str(_clone(tmp_path)),
    )
    assert error is None
    assert spawn_mod._parse_domains("USAB,VIS,RESP,A11Y,SEO") == [
        "usability",
        "visual",
        "responsive",
        "accessibility",
        "seo",
    ]
    assert spawn_mod._parse_domains("PERF-WEB,CWV") == [
        "web-performance",
        "core-web-vitals",
    ]
    assert spawn_mod._parse_domains("USAB,usability") == ["usability"]


def test_spawn_schema_has_worker_prompt_not_reject_only_args() -> None:
    names = inspect.signature(spawn_mod.spawn_quality_checks_worker).parameters
    assert "worker_prompt" in names
    assert "task" not in names
    for extra in ("surfaces", "severity", "ticket_id", "file_issues"):
        assert extra not in names


def test_unknown_domain_slug_is_rejected(tmp_path) -> None:
    error = spawn_mod.validate_spawn_args(
        run_id="r1",
        isolation_group="usab-a11y",
        domains="not-a-domain",
        starting_url="https://example.com",
        clone_path=str(_clone(tmp_path)),
    )
    assert error is not None
    assert "unknown domain slug" in error


def test_clone_outside_workspace_is_rejected(tmp_path) -> None:
    clone = _clone(tmp_path)
    workspace = tmp_path / "session"
    workspace.mkdir()
    with patch.object(
        spawn_mod, "current_session_workspace", return_value=str(workspace)
    ):
        error = spawn_mod.validate_spawn_args(
            run_id="r1",
            isolation_group="usab-a11y",
            domains="usability",
            starting_url="https://example.com",
            clone_path=str(clone),
        )
    assert error is not None
    assert "session workspace" in error


def test_executor_hosted_clone_is_accepted() -> None:
    clone = "/workspace/exec/sess/github_tools_abc/quality-automation"
    workspace = "/workspace/exec/sess"
    with (
        patch.object(spawn_mod, "current_session_workspace", return_value=workspace),
        patch.object(
            spawn_mod,
            "executor_path_info",
            return_value={"name": "quality-automation", "is_dir": True},
        ),
    ):
        error = spawn_mod.validate_spawn_args(
            run_id="smoke1",
            isolation_group="usab-a11y",
            domains="usability,accessibility",
            starting_url="https://staging.your-org.com",
            clone_path=clone,
        )
    assert error is None


def test_executor_hosted_clone_missing_is_rejected() -> None:
    clone = "/workspace/exec/sess/github_tools_abc/quality-automation"
    workspace = "/workspace/exec/sess"
    with (
        patch.object(spawn_mod, "current_session_workspace", return_value=workspace),
        patch.object(spawn_mod, "executor_path_info", return_value=None),
    ):
        error = spawn_mod.validate_spawn_args(
            run_id="smoke1",
            isolation_group="usab-a11y",
            domains="usability",
            starting_url="https://staging.your-org.com",
            clone_path=clone,
        )
    assert error == "clone_path is not a directory"


def test_surface_list_is_rejected(tmp_path) -> None:
    error = spawn_mod.validate_spawn_args(
        run_id="r1",
        isolation_group="usab-a11y",
        domains="usability",
        starting_url="https://example.com",
        clone_path=str(_clone(tmp_path)),
        surfaces="https://example.com/login",
    )
    assert error is not None
    assert "surface" in error


def test_bad_slug_does_not_start_a_worker(tmp_path) -> None:
    with patch.object(spawn_mod, "_worker_tool") as worker:
        result = spawn_mod.spawn_quality_checks_worker(
            run_id="r1",
            isolation_group="usab-a11y",
            domains="not-a-domain",
            starting_url="https://example.com",
            clone_path=str(_clone(tmp_path)),
            tool_context=MagicMock(),
        )
    worker.assert_not_called()
    assert result["status"] == "failed"
    assert result["skip_reason"] == "spawn_failed"


def test_spawn_returns_running_before_worker_finishes(tmp_path) -> None:
    clone = _clone(tmp_path)
    started = threading.Event()
    release = threading.Event()

    async def fake_run_async(*, args, tool_context):
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        return "button has no accessible name"

    tool = MagicMock()
    tool.run_async = fake_run_async
    with (
        patch.object(spawn_mod, "_worker_tool", return_value=tool),
        patch.object(spawn_mod, "_stop_profile", new_callable=MagicMock),
        patch.object(
            spawn_mod, "current_session_workspace", return_value=str(tmp_path)
        ),
    ):
        started_job = spawn_mod.spawn_quality_checks_worker(
            run_id="r1",
            isolation_group="usab-a11y",
            domains="usability",
            starting_url="https://example.com",
            clone_path=str(clone),
            tool_context=MagicMock(),
        )
        assert started.wait(timeout=2)  # nosec
        assert started_job["status"] == "running"
        assert "observation_paths" not in started_job
        release.set()
        result = spawn_mod.collect_quality_checks_worker(
            spawn_id=started_job["spawn_id"]
        )
    assert result["status"] == "ok"
    assert result["remaining"] == 0


def test_worker_crash_is_spawn_failed_not_a_pass(tmp_path) -> None:
    clone = _clone(tmp_path)
    tool = MagicMock()
    tool.run_async = AsyncMock(side_effect=RuntimeError("child died"))
    with (
        patch.object(spawn_mod, "_worker_tool", return_value=tool),
        patch.object(spawn_mod, "_stop_profile", new_callable=MagicMock),
        patch.object(
            spawn_mod, "current_session_workspace", return_value=str(tmp_path)
        ),
    ):
        result = spawn_mod.spawn_quality_checks_worker(
            run_id="r1",
            isolation_group="usab-a11y",
            domains="usability",
            starting_url="https://example.com",
            clone_path=str(clone),
            tool_context=MagicMock(),
        )
        result = spawn_mod.collect_quality_checks_worker(spawn_id=result["spawn_id"])
    assert result["status"] == "failed"
    assert result["skip_reason"] == "spawn_failed"
    assert "USAB passed" not in str(result)


def test_empty_output_is_evidence_incomplete(tmp_path) -> None:
    clone = _clone(tmp_path)
    tool = MagicMock()
    tool.run_async = AsyncMock(return_value="   ")
    with (
        patch.object(spawn_mod, "_worker_tool", return_value=tool),
        patch.object(spawn_mod, "_stop_profile", new_callable=MagicMock),
        patch.object(
            spawn_mod, "current_session_workspace", return_value=str(tmp_path)
        ),
    ):
        started = spawn_mod.spawn_quality_checks_worker(
            run_id="r1",
            isolation_group="usab-a11y",
            domains="usability",
            starting_url="https://example.com",
            clone_path=str(clone),
            tool_context=MagicMock(),
        )
        result = spawn_mod.collect_quality_checks_worker(spawn_id=started["spawn_id"])
    assert result["status"] == "failed"
    assert result["skip_reason"] == "evidence_incomplete"


def test_valid_spawn_writes_observation_paths(tmp_path) -> None:
    clone = _clone(tmp_path)
    tool = MagicMock()
    tool.run_async = AsyncMock(return_value="button has no accessible name")
    with (
        patch.object(spawn_mod, "_worker_tool", return_value=tool),
        patch.object(spawn_mod, "_stop_profile", new_callable=MagicMock),
        patch.object(
            spawn_mod, "current_session_workspace", return_value=str(tmp_path)
        ),
    ):
        started = spawn_mod.spawn_quality_checks_worker(
            run_id="r1",
            isolation_group="usab-a11y",
            domains="USAB,VIS",
            starting_url="https://example.com",
            clone_path=str(clone),
            tool_context=MagicMock(),
            worker_prompt="stop after 5 pages",
        )
        assert started["status"] == "running"
        result = spawn_mod.collect_quality_checks_worker(spawn_id=started["spawn_id"])
    assert result["status"] == "ok"
    assert result["browser_profile"].startswith("qchecks-")
    assert result["observation_paths"]
    assert any(path.endswith("observations.md") for path in result["observation_paths"])
    request = tool.run_async.await_args.kwargs["args"]["request"]
    assert str(clone) in request
    assert "applicability.md" in request
    assert "perf/CWV" in request
    assert "worker_prompt: stop after 5 pages" in request
    assert "domains: usability, visual" in request
    assert result["domains"] == ["usability", "visual"]


def test_spawn_starts_when_clone_exists_only_on_executor() -> None:
    clone = "/workspace/exec/sess/github_tools_abc/quality-automation"
    workspace = "/workspace/exec/sess"
    obs = f"{workspace}/qvalidator/smoke1/usab-a11y/observations.md"
    tool = MagicMock()
    tool.run_async = AsyncMock(return_value="measured")
    with (
        patch.object(spawn_mod, "_worker_tool", return_value=tool),
        patch.object(spawn_mod, "_stop_profile", new_callable=MagicMock),
        patch.object(spawn_mod, "current_session_workspace", return_value=workspace),
        patch.object(
            spawn_mod,
            "executor_path_info",
            return_value={"name": "quality-automation", "is_dir": True},
        ),
        patch.object(
            spawn_mod,
            "search_files",
            return_value=[{"path": obs, "name": "observations.md"}],
        ),
        patch.object(spawn_mod, "create_directory", return_value={"success": True}),
        patch.object(spawn_mod, "write_file", return_value={"success": True}),
    ):
        started = spawn_mod.spawn_quality_checks_worker(
            run_id="smoke1",
            isolation_group="usab-a11y",
            domains="usability,accessibility",
            starting_url="https://staging.your-org.com",
            clone_path=clone,
            tool_context=MagicMock(),
        )
        result = spawn_mod.collect_quality_checks_worker(spawn_id=started["spawn_id"])
    assert result["status"] == "ok"
    tool.run_async.assert_called_once()
    assert clone in tool.run_async.await_args.kwargs["args"]["request"]


def test_fourth_spawn_waits_while_three_are_in_flight(tmp_path) -> None:
    clone = _clone(tmp_path)
    in_flight = 0
    max_seen = 0
    lock = threading.Lock()
    three_running = threading.Event()
    release = threading.Event()

    async def fake_run_async(*, args, tool_context):
        nonlocal in_flight, max_seen
        with lock:
            in_flight += 1
            max_seen = max(max_seen, in_flight)
            if in_flight == 3:
                three_running.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        with lock:
            in_flight -= 1
        return "ok"

    tool = MagicMock()
    tool.run_async = fake_run_async
    with (
        patch.object(spawn_mod, "_worker_tool", return_value=tool),
        patch.object(spawn_mod, "_stop_profile", new_callable=MagicMock),
        patch.object(
            spawn_mod, "current_session_workspace", return_value=str(tmp_path)
        ),
    ):
        starts = [
            spawn_mod.spawn_quality_checks_worker(
                run_id="r1",
                isolation_group=f"group-{i}",
                domains="usability",
                starting_url="https://example.com",
                clone_path=str(clone),
                tool_context=MagicMock(),
            )
            for i in range(4)
        ]
        assert three_running.wait(timeout=2)  # nosec
        time.sleep(0.05)
        assert max_seen == 3
        assert all(job["status"] == "running" for job in starts)
        release.set()
        results = [spawn_mod.collect_quality_checks_worker() for _ in range(4)]

    assert max_seen == 3
    assert all(result["status"] == "ok" for result in results)
    profiles = {result["browser_profile"] for result in results}
    assert len(profiles) == 4
    idle = spawn_mod.collect_quality_checks_worker()
    assert idle["status"] == "idle"


def test_collect_returns_first_finished_group(tmp_path) -> None:
    clone = _clone(tmp_path)
    slow = threading.Event()

    async def fake_run_async(*, args, tool_context):
        if "isolation_group: W-slow" in args["request"]:
            while not slow.is_set():
                await asyncio.sleep(0.01)
        return "ok"

    tool = MagicMock()
    tool.run_async = fake_run_async
    with (
        patch.object(spawn_mod, "_worker_tool", return_value=tool),
        patch.object(spawn_mod, "_stop_profile", new_callable=MagicMock),
        patch.object(
            spawn_mod, "current_session_workspace", return_value=str(tmp_path)
        ),
    ):
        spawn_mod.spawn_quality_checks_worker(
            run_id="r1",
            isolation_group="W-slow",
            domains="usability",
            starting_url="https://example.com",
            clone_path=str(clone),
            tool_context=MagicMock(),
        )
        spawn_mod.spawn_quality_checks_worker(
            run_id="r1",
            isolation_group="W-fast",
            domains="seo",
            starting_url="https://example.com",
            clone_path=str(clone),
            tool_context=MagicMock(),
        )
        time.sleep(0.1)
        first = spawn_mod.collect_quality_checks_worker()
        assert first["isolation_group"] == "W-fast"
        assert first["remaining"] == 1
        slow.set()
        second = spawn_mod.collect_quality_checks_worker()
        assert second["isolation_group"] == "W-slow"
        assert second["remaining"] == 0


def test_collect_does_not_take_another_sessions_worker(tmp_path) -> None:
    clone = _clone(tmp_path)
    release_a = threading.Event()

    async def fake_run_async(*, args, tool_context):
        if "isolation_group: sess-a" in args["request"]:
            while not release_a.is_set():
                await asyncio.sleep(0.01)
        return "ok"

    tool = MagicMock()
    tool.run_async = fake_run_async
    with (
        patch.object(spawn_mod, "_worker_tool", return_value=tool),
        patch.object(spawn_mod, "_stop_profile", new_callable=MagicMock),
        patch.object(
            spawn_mod, "current_session_workspace", return_value=str(tmp_path)
        ),
    ):
        with patch.object(spawn_mod, "current_session_name", return_value="sess-a"):
            spawn_mod.spawn_quality_checks_worker(
                run_id="r1",
                isolation_group="sess-a",
                domains="usability",
                starting_url="https://example.com",
                clone_path=str(clone),
                tool_context=MagicMock(),
            )
        with patch.object(spawn_mod, "current_session_name", return_value="sess-b"):
            spawn_mod.spawn_quality_checks_worker(
                run_id="r1",
                isolation_group="sess-b",
                domains="seo",
                starting_url="https://example.com",
                clone_path=str(clone),
                tool_context=MagicMock(),
            )
        time.sleep(0.1)
        with patch.object(spawn_mod, "current_session_name", return_value="sess-a"):
            holder: dict = {}
            waiter = threading.Thread(
                target=lambda: holder.setdefault(
                    "result", spawn_mod.collect_quality_checks_worker()
                ),
                daemon=True,
            )
            waiter.start()
            waiter.join(timeout=0.2)
            assert waiter.is_alive()  # nosec — must still be waiting on sess-a
            release_a.set()
            waiter.join(timeout=2.0)
            assert not waiter.is_alive()  # nosec
            result = holder["result"]
            assert result["isolation_group"] == "sess-a"
            assert result["remaining"] == 0
        with patch.object(spawn_mod, "current_session_name", return_value="sess-b"):
            other = spawn_mod.collect_quality_checks_worker()
            assert other["isolation_group"] == "sess-b"
            assert other["remaining"] == 0
