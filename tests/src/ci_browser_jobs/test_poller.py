"""Unit tests for CiBrowserJobPoller's job execution and shutdown drain."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.ci_browser_jobs.poller import CiBrowserJobPoller


def _make_poller(agents: dict | None = None) -> CiBrowserJobPoller:
    poller = CiBrowserJobPoller(
        store=MagicMock(),
        session_service=MagicMock(
            create_session=AsyncMock(),
            delete_session=AsyncMock(),
            get_session=AsyncMock(return_value=MagicMock(events=[object()])),
        ),
        agents=agents or {"discovery_agent": MagicMock()},
    )
    poller._store.save_session = AsyncMock()
    poller._store.mark_interrupted = AsyncMock()
    poller._store.fail_running = AsyncMock()
    poller._store.update_progress = AsyncMock()
    poller._store.reap_stale_sync = MagicMock(return_value=[])
    return poller


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_name", ["spec_coder_agent", "spec_coder_agent_non_ui"])
async def test_ci_coder_disables_redundant_file_reinjection(agent_name):
    from src.callbacks.context_evidence import REINJECT_FILE_CACHE_STATE_KEY

    poller = _make_poller(agents={agent_name: MagicMock()})
    with patch("src.ci_browser_jobs.poller._run_turn", AsyncMock(return_value="done")):
        await poller._run_agent_turn(agent_name, "Implement the spec")
    assert (
        poller._session_service.create_session.await_args.kwargs["state"][
            REINJECT_FILE_CACHE_STATE_KEY
        ]
        is False
    )


@pytest.mark.asyncio
async def test_run_agent_turn_returns_final_text() -> None:
    poller = _make_poller()

    with patch(
        "src.ci_browser_jobs.poller._run_turn",
        AsyncMock(return_value="findings: all clear"),
    ) as run_turn:
        result = await poller._run_agent_turn("discovery_agent", "explore the site")

    assert result == "findings: all clear"  # nosec
    run_turn.assert_awaited_once()
    assert run_turn.await_args.kwargs.get("workflow") == "discovery_agent"  # nosec
    create_kwargs = poller._session_service.create_session.await_args.kwargs
    assert create_kwargs["state"]["cost_attribution"]["workflow"] == "discovery_agent"  # nosec
    assert create_kwargs["state"]["cost_attribution"]["cost_source"] == "ci_browser"  # nosec
    poller._session_service.create_session.assert_awaited_once()  # nosec
    # Usage must remain in storage_messages for Cost; do not CASCADE-delete.
    poller._session_service.delete_session.assert_not_awaited()  # nosec


@pytest.mark.asyncio
async def test_run_agent_turn_raises_for_unknown_agent() -> None:
    poller = _make_poller(agents={"discovery_agent": MagicMock()})

    with pytest.raises(
        ValueError, match="No agent registered for force_agent 'spec_agent'"
    ):
        await poller._run_agent_turn("spec_agent", "propose a spec")


@pytest.mark.asyncio
async def test_run_agent_turn_keeps_session_on_failure() -> None:
    poller = _make_poller()

    with patch(
        "src.ci_browser_jobs.poller._run_turn",
        AsyncMock(side_effect=RuntimeError("boom")),
    ):
        with pytest.raises(RuntimeError, match="boom"):
            await poller._run_agent_turn("discovery_agent", "explore the site")

    poller._session_service.delete_session.assert_not_awaited()  # nosec


@pytest.mark.asyncio
async def test_run_job_marks_completed_on_success() -> None:
    poller = _make_poller()
    poller._store.claim_next = AsyncMock()
    poller._store.mark_done = AsyncMock()
    poller._store.heartbeat = MagicMock()

    with patch.object(poller, "_run_agent_turn", AsyncMock(return_value="all good")):
        await poller._run_job(
            {"id": "job-1", "force_agent": "discovery_agent", "prompt": "explore"}
        )

    poller._store.mark_done.assert_awaited_once_with(
        "job-1", status="completed", result_text="all good"
    )


@pytest.mark.asyncio
async def test_run_job_notifies_dashboard_after_mark_done() -> None:
    poller = _make_poller()
    poller._store.mark_done = AsyncMock()
    poller._store.heartbeat = MagicMock()
    job = {
        "id": "job-1",
        "force_agent": "discovery_agent",
        "prompt": "explore",
        "dashboard": {"stage": "quality_check"},
    }

    with (
        patch.object(poller, "_run_agent_turn", AsyncMock(return_value="all good")),
        patch("src.ci_browser_jobs.poller.finalize_job") as finalize,
    ):
        await poller._run_job(job)

    finalize.assert_called_once_with(
        job, agent_status="completed", result_text="all good"
    )


@pytest.mark.asyncio
async def test_adopt_job_notifies_running() -> None:
    poller = _make_poller()
    job = {"id": "job-1", "force_agent": "discovery_agent", "prompt": "explore"}

    with (
        patch.object(poller, "_run_job", AsyncMock()),
        patch("src.ci_browser_jobs.poller.finalize_job") as finalize,
    ):
        await poller._adopt_job(job, MagicMock(), MagicMock())

    finalize.assert_called_once_with(job, agent_status="running", result_text="")


@pytest.mark.asyncio
async def test_run_job_marks_failed_on_exception() -> None:
    poller = _make_poller()
    poller._store.mark_done = AsyncMock()
    poller._store.heartbeat = MagicMock()

    with patch.object(
        poller, "_run_agent_turn", AsyncMock(side_effect=RuntimeError("agent exploded"))
    ):
        await poller._run_job(
            {"id": "job-1", "force_agent": "discovery_agent", "prompt": "explore"}
        )

    poller._store.mark_done.assert_awaited_once_with(
        "job-1", status="failed", result_text="agent exploded"
    )


@pytest.mark.asyncio
async def test_run_job_heartbeats_while_event_loop_is_blocked() -> None:
    poller = _make_poller()
    poller._store.mark_done = AsyncMock()
    poller._store.heartbeat = MagicMock()

    async def _blocking_turn(*_args, **_kwargs) -> str:
        # Reproduces a synchronous ADK callback/tool starving the server loop.
        time.sleep(0.05)
        return "done"

    with (
        patch.object(poller, "_run_agent_turn", side_effect=_blocking_turn),
        patch("src.ci_browser_jobs.poller._HEARTBEAT_INTERVAL_S", 0.01),
        patch("src.ci_browser_jobs.poller._CANCEL_POLL_S", 0.01),
    ):
        await poller._run_job(
            {"id": "job-1", "force_agent": "discovery_agent", "prompt": "explore"}
        )

    assert poller._store.heartbeat.call_count >= 2  # nosec


@pytest.mark.asyncio
async def test_stop_cancels_active_jobs_and_marks_interrupted() -> None:
    poller = _make_poller()
    poller._store.heartbeat = MagicMock()
    blocked = asyncio.Event()

    async def _never_finishes(*_args, **_kwargs) -> str:
        await blocked.wait()
        return "unreachable"

    with (
        patch.object(poller, "_run_agent_turn", side_effect=_never_finishes),
        patch.object(poller, "_notify", AsyncMock()) as notify,
    ):
        task = asyncio.create_task(
            poller._run_job(
                {
                    "id": "job-1",
                    "force_agent": "discovery_agent",
                    "prompt": "explore",
                }
            )
        )
        poller._active_jobs["job-1"] = task
        # Let the semaphore + heartbeat start.
        await asyncio.sleep(0)

        await poller.stop()

    poller._store.mark_interrupted.assert_awaited_once_with("job-1")
    poller._store.fail_running.assert_not_awaited()
    assert poller._active_jobs == {}  # nosec
    assert task.cancelled() or task.done()  # nosec
    notify.assert_awaited_once()
    assert notify.await_args.kwargs["agent_status"] == "failed"  # nosec


@pytest.mark.asyncio
async def test_stop_does_not_overwrite_via_cancelled_run_job() -> None:
    """Cancelled _run_job must not mark_done; stop() owns the interrupted write."""
    poller = _make_poller()
    poller._store.mark_done = AsyncMock()
    poller._store.heartbeat = MagicMock()
    blocked = asyncio.Event()

    async def _never_finishes(*_args, **_kwargs) -> str:
        await blocked.wait()
        return "unreachable"

    with (
        patch.object(poller, "_run_agent_turn", side_effect=_never_finishes),
        patch.object(poller, "_notify", AsyncMock()) as notify,
    ):
        task = asyncio.create_task(
            poller._run_job(
                {
                    "id": "job-2",
                    "force_agent": "discovery_agent",
                    "prompt": "explore",
                    "user_id": "u1",
                    "session_id": "s1",
                }
            )
        )
        poller._active_jobs["job-2"] = task
        await asyncio.sleep(0)
        await poller.stop()

    poller._store.mark_done.assert_not_awaited()
    poller._store.mark_interrupted.assert_awaited_once()
    notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_heartbeat_miss_cancels_active_job_as_builder_stop() -> None:
    poller = _make_poller()
    poller._loop = asyncio.get_running_loop()
    poller._store.heartbeat = MagicMock(return_value=False)
    poller._store.mark_done = AsyncMock()
    blocked = asyncio.Event()

    async def _never_finishes(*_args, **_kwargs) -> str:
        await blocked.wait()
        return "unreachable"

    with (
        patch.object(poller, "_run_agent_turn", side_effect=_never_finishes),
        patch("src.ci_browser_jobs.poller._HEARTBEAT_INTERVAL_S", 0.01),
        patch.object(poller, "_notify", AsyncMock()) as notify,
    ):
        task = asyncio.create_task(
            poller._run_job(
                {
                    "id": "job-stop",
                    "force_agent": "discovery_agent",
                    "prompt": "explore",
                }
            )
        )
        poller._active_jobs["job-stop"] = task
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=2)

    assert task.done()  # nosec
    notify.assert_awaited()
    assert notify.await_args.kwargs["agent_status"] == "cancelled"  # nosec
    poller._store.mark_done.assert_not_awaited()
    poller._store.mark_interrupted.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_poll_stops_job_between_heartbeats() -> None:
    poller = _make_poller()
    poller._loop = asyncio.get_running_loop()
    poller._store.heartbeat = MagicMock(return_value=True)
    poller._store.is_running = MagicMock(return_value=False)
    poller._store.mark_done = AsyncMock()
    blocked = asyncio.Event()

    async def _never_finishes(*_args, **_kwargs) -> str:
        await blocked.wait()
        return "unreachable"

    with (
        patch.object(poller, "_run_agent_turn", side_effect=_never_finishes),
        patch("src.ci_browser_jobs.poller._HEARTBEAT_INTERVAL_S", 30),
        patch("src.ci_browser_jobs.poller._CANCEL_POLL_S", 0.01),
        patch.object(poller, "_notify", AsyncMock()) as notify,
    ):
        task = asyncio.create_task(
            poller._run_job(
                {
                    "id": "job-poll-stop",
                    "force_agent": "discovery_agent",
                    "prompt": "explore",
                }
            )
        )
        poller._active_jobs["job-poll-stop"] = task
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=2)

    assert task.done()  # nosec
    poller._store.is_running.assert_called()
    notify.assert_awaited()
    assert notify.await_args.kwargs["agent_status"] == "cancelled"  # nosec


@pytest.mark.asyncio
async def test_active_jobs_cleared_when_task_completes() -> None:
    poller = _make_poller()
    jobs = [
        {
            "id": "job-1",
            "force_agent": "discovery_agent",
            "prompt": "explore",
        }
    ]

    def _claim_next_sync() -> dict | None:
        return jobs.pop(0) if jobs else None

    poller._store.claim_next_sync = MagicMock(side_effect=_claim_next_sync)
    poller._store.mark_done = AsyncMock()
    poller._store.heartbeat = MagicMock()
    poller._stopping = False

    with patch.object(poller, "_run_agent_turn", AsyncMock(return_value="ok")):
        poller.start()
        for _ in range(50):
            if not poller._active_jobs:
                await asyncio.sleep(0.01)
            else:
                break
        for _ in range(50):
            if not poller._active_jobs:
                break
            await asyncio.sleep(0.01)
        await poller.stop()

    assert "job-1" not in poller._active_jobs  # nosec


@pytest.mark.asyncio
async def test_poller_claims_while_event_loop_is_blocked() -> None:
    """Claiming must not share fate with a blocked ADK event loop.

    Production: spec-coder job f90996e3 ran 18:31-22:58 UTC on the same
    loop. Verify jobs submitted at 21:09 stayed pending until
    ci_browser_jobs_poll_status failed them as 'poller unavailable for 60s'.
    Heartbeats were already threaded for this; the claim loop was not.
    """
    poller = _make_poller()
    poller._store.claim_next = AsyncMock(return_value=None)
    poller._store.claim_next_sync = MagicMock(return_value=None)
    poller._store.heartbeat = MagicMock()
    poller.start()
    time.sleep(0.05)
    await poller.stop()

    assert (  # nosec
        poller._store.claim_next.await_count + poller._store.claim_next_sync.call_count
        >= 1
    )


@pytest.mark.asyncio
async def test_poller_keeps_claiming_after_adopt_error() -> None:
    # A failed adopt must not kill the claim thread. If it does, later
    # submits stay pending until poll_status false-fails them.
    poller = _make_poller()
    claims = [
        {"id": "job-1", "force_agent": "discovery_agent", "prompt": "a"},
        {"id": "job-2", "force_agent": "discovery_agent", "prompt": "b"},
    ]

    def _claim_next_sync() -> dict | None:
        return claims.pop(0) if claims else None

    poller._store.claim_next_sync = MagicMock(side_effect=_claim_next_sync)
    poller._store.heartbeat = MagicMock()
    poller._loop = asyncio.get_running_loop()
    with (
        patch.object(
            poller,
            "_start_heartbeat",
            side_effect=[RuntimeError("cannot start thread"), poller._start_heartbeat],
        ),
        patch("src.ci_browser_jobs.poller._POLL_INTERVAL_S", 0.01),
    ):
        poller.start()
        for _ in range(100):
            if poller._store.claim_next_sync.call_count >= 2:
                break
            await asyncio.sleep(0.01)
        await poller.stop()

    assert poller._store.claim_next_sync.call_count >= 2  # nosec


@pytest.mark.asyncio
async def test_verifier_envelope_seeds_trusted_inputs_and_preserves_plain_prompt():
    from src.callbacks.context_evidence import REINJECT_FILE_CACHE_STATE_KEY
    from src.ci_browser_jobs.prompt_envelope import (
        VERIFICATION_STATE_KEY,
        encode_verification_prompt,
    )

    poller = _make_poller(agents={"discovery_agent_verify": MagicMock()})
    with patch(
        "src.ci_browser_jobs.poller._run_turn", AsyncMock(return_value="done")
    ) as run_turn:
        await poller._run_agent_turn(
            "discovery_agent_verify",
            encode_verification_prompt("external issue text", "trusted URL"),
        )
    state = poller._session_service.create_session.await_args.kwargs["state"]
    assert state[VERIFICATION_STATE_KEY]["inputs"] == "trusted URL"
    assert state[REINJECT_FILE_CACHE_STATE_KEY] is False
    assert run_turn.await_args.args[3] == "external issue text"


@pytest.mark.asyncio
async def test_adopt_does_not_pass_original_prompt_to_run_async() -> None:
    poller = _make_poller()
    with patch(
        "src.ci_browser_jobs.poller._run_turn", AsyncMock(return_value="done")
    ) as run_turn:
        await poller._run_agent_turn(
            "discovery_agent",
            "ORIGINAL PROMPT",
            job={"id": "job-1", "user_id": "u1", "session_id": "s1"},
        )
    assert run_turn.await_args.kwargs.get("resume") is True
    poller._session_service.create_session.assert_not_awaited()
    poller._store.save_session.assert_not_awaited()
    poller._session_service.get_session.assert_awaited_once()


@pytest.mark.asyncio
async def test_adopt_empty_session_reuses_ids_with_original_prompt() -> None:
    poller = _make_poller()
    poller._session_service.get_session = AsyncMock(return_value=None)
    with patch(
        "src.ci_browser_jobs.poller._run_turn", AsyncMock(return_value="done")
    ) as run_turn:
        await poller._run_agent_turn(
            "discovery_agent",
            "ORIGINAL PROMPT",
            job={"id": "job-1", "user_id": "u1", "session_id": "s1"},
        )
    assert run_turn.await_args.kwargs.get("resume") is False  # nosec
    create = poller._session_service.create_session
    create.assert_awaited_once()
    assert create.await_args.kwargs["user_id"] == "u1"  # nosec
    assert create.await_args.kwargs["session_id"] == "s1"  # nosec
    poller._store.save_session.assert_not_awaited()  # nosec


@pytest.mark.asyncio
async def test_adopt_empty_events_reuses_ids_without_create() -> None:
    poller = _make_poller()
    poller._session_service.get_session = AsyncMock(return_value=MagicMock(events=[]))
    with patch(
        "src.ci_browser_jobs.poller._run_turn", AsyncMock(return_value="done")
    ) as run_turn:
        await poller._run_agent_turn(
            "discovery_agent",
            "ORIGINAL PROMPT",
            job={"id": "job-1", "user_id": "u1", "session_id": "s1"},
        )
    assert run_turn.await_args.kwargs.get("resume") is False  # nosec
    poller._session_service.create_session.assert_not_awaited()  # nosec
    poller._store.save_session.assert_not_awaited()  # nosec


@pytest.mark.asyncio
async def test_claimed_running_without_ids_is_a_fresh_start() -> None:
    """claim_next rewrites interrupted → running; SQL must not hand us this row.

    A genuine pending claim also looks like running + no ids. Mint a session.
    """
    poller = _make_poller()
    with patch("src.ci_browser_jobs.poller._run_turn", AsyncMock(return_value="done")):
        await poller._run_agent_turn(
            "discovery_agent",
            "ORIGINAL PROMPT",
            job={"id": "job-1", "status": "running"},
        )
    poller._store.save_session.assert_awaited_once()
    poller._session_service.create_session.assert_awaited_once()


@pytest.mark.asyncio
async def test_interrupted_without_ids_fails_closed() -> None:
    poller = _make_poller()
    with patch(
        "src.ci_browser_jobs.poller._run_turn", AsyncMock(return_value="done")
    ) as run_turn:
        with pytest.raises(ValueError, match="Cannot resume this session"):
            await poller._run_agent_turn(
                "discovery_agent",
                "ORIGINAL PROMPT",
                job={"id": "job-1", "status": "interrupted"},
            )
    run_turn.assert_not_awaited()
    poller._session_service.create_session.assert_not_awaited()  # nosec
    poller._store.save_session.assert_not_awaited()  # nosec


@pytest.mark.asyncio
async def test_save_session_miss_does_not_start_a_turn() -> None:
    poller = _make_poller()
    poller._store.save_session = AsyncMock(return_value=False)
    job = {"id": "job-1", "status": "running"}
    with patch(
        "src.ci_browser_jobs.poller._run_turn", AsyncMock(return_value="done")
    ) as run_turn:
        with pytest.raises(ValueError, match="Interrupted before a session was saved"):
            await poller._run_agent_turn("discovery_agent", "prompt", job=job)
    run_turn.assert_not_awaited()
    poller._session_service.create_session.assert_not_awaited()
    assert "session_id" not in job


@pytest.mark.asyncio
async def test_first_start_saves_session_before_create() -> None:
    poller = _make_poller()
    order: list[str] = []
    job = {"id": "job-1"}

    def _save(*_a, **_k):
        order.append("save")
        return True

    poller._store.save_session = AsyncMock(side_effect=_save)
    poller._session_service.create_session = AsyncMock(
        side_effect=lambda *_a, **_k: order.append("create")
    )
    with patch("src.ci_browser_jobs.poller._run_turn", AsyncMock(return_value="done")):
        await poller._run_agent_turn(
            "discovery_agent",
            "prompt",
            job=job,
        )
    assert order == ["save", "create"]  # nosec
    assert job["user_id"].startswith("ci-browser-job-")  # nosec
    assert job["session_id"]


@pytest.mark.asyncio
async def test_run_turn_writes_progress_from_thought_and_tool() -> None:
    from src.ci_browser_jobs.poller import _run_turn

    thought = SimpleNamespace(
        content=SimpleNamespace(
            role="model",
            parts=[
                SimpleNamespace(text="Checking specs", thought=True, function_call=None)
            ],
        ),
        actions=None,
        is_final_response=lambda: False,
    )
    tool = SimpleNamespace(
        content=SimpleNamespace(
            role="model",
            parts=[
                SimpleNamespace(
                    text=None,
                    thought=False,
                    function_call=SimpleNamespace(name="get_github_issue"),
                )
            ],
        ),
        actions=None,
        is_final_response=lambda: False,
    )
    final = SimpleNamespace(
        content=SimpleNamespace(
            role="model",
            parts=[SimpleNamespace(text="done", thought=False, function_call=None)],
        ),
        actions=None,
        is_final_response=lambda: True,
    )

    async def _events(**_kwargs):
        for event in (thought, tool, final):
            yield event

    store = MagicMock()
    store.update_progress = AsyncMock()
    with (
        patch("src.ci_browser_jobs.poller.bind_session_workspace"),
        patch("src.ci_browser_jobs.poller.release_session_workspace"),
        patch("src.ci_browser_jobs.poller.clear_log_context"),
        patch("src.ci_browser_jobs.poller.bind_log_context"),
        patch("src.ci_browser_jobs.poller.default_run_config", return_value=None),
    ):
        result = await _run_turn(
            SimpleNamespace(run_async=_events),
            "u1",
            "s1",
            "prompt",
            workflow="discovery_agent",
            job_id="job-1",
            store=store,
        )

    assert result == "done"  # nosec
    assert store.update_progress.await_count >= 1  # nosec
    snapshot = store.update_progress.await_args.args[1]
    assert snapshot["kind"] in {"tool", "step"}  # nosec
    assert (
        any(step.get("kind") == "tool" for step in snapshot.get("steps", []))
        or "github" in snapshot["current"].lower()
    )  # nosec


@pytest.mark.asyncio
async def test_stop_marks_interrupted_while_heartbeat_still_running() -> None:
    poller = _make_poller()
    poller._store.heartbeat = MagicMock()
    blocked = asyncio.Event()
    heartbeat_count_at_interrupt: list[int] = []

    async def _mark(job_id: str) -> None:
        heartbeat_count_at_interrupt.append(poller._store.heartbeat.call_count)

    poller._store.mark_interrupted = AsyncMock(side_effect=_mark)

    async def _never_finishes(*_args, **_kwargs) -> str:
        await blocked.wait()
        return "unreachable"

    with patch.object(poller, "_run_agent_turn", side_effect=_never_finishes):
        task = asyncio.create_task(
            poller._run_job(
                {
                    "id": "job-1",
                    "force_agent": "discovery_agent",
                    "prompt": "explore",
                }
            )
        )
        poller._active_jobs["job-1"] = task
        await asyncio.sleep(0)
        await poller.stop()

    assert heartbeat_count_at_interrupt
    assert heartbeat_count_at_interrupt[0] >= 1


@pytest.mark.asyncio
async def test_run_turn_binds_session_workspace() -> None:
    """ci_browser jobs must bind the executor workspace on the run task."""
    from src.ci_browser_jobs.poller import _run_turn

    runner = MagicMock()

    async def _events(*_args, **_kwargs):
        event = MagicMock()
        event.is_final_response.return_value = True
        event.content.parts = [MagicMock(text="ok", thought=False)]
        event.actions = None
        yield event

    runner.run_async = _events
    with (
        patch("src.ci_browser_jobs.poller.bind_session_workspace") as bind_ws,
        patch("src.ci_browser_jobs.poller.release_session_workspace") as release_ws,
    ):
        result = await _run_turn(
            runner,
            "ci-browser-job-abc",
            "29c25908-faef-4fd9-872a-62f1a68ff488",
            "review the PR",
            workflow="code_reviewer_agent",
        )

    assert result == "ok"  # nosec
    bind_ws.assert_called_once_with("29c25908-faef-4fd9-872a-62f1a68ff488")
    release_ws.assert_called_once()


def test_heartbeat_cancels_superseded_job() -> None:
    poller = _make_poller()
    poller._store.heartbeat = MagicMock(return_value=True)
    poller._store.cancel_running_sync = MagicMock(return_value=True)
    poller._loop = None
    job = {
        "id": "job-1",
        "dashboard": {
            "stage": "issue_to_spec",
            "repository": "your-org/demo",
            "source_issue_number": 7,
        },
    }
    stop = threading.Event()
    with patch("src.ci_browser_jobs.poller.job_is_superseded", return_value=True):
        poller._heartbeat_loop("job-1", stop, job)

    poller._store.cancel_running_sync.assert_called_once_with(
        "job-1",
        result_text="Stopped: stage already completed",
    )
