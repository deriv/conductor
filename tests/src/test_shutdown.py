"""Tests for the graceful-shutdown drain coordinator.

Background singletons (cron scheduler, CI browser poller, Core Brain poller)
must stop at SIGTERM rather than after uvicorn finishes draining HTTP
connections, or they double-fire next to the new replica during the abort
window. See ``src/shutdown.py``.
"""

from __future__ import annotations

import asyncio

import pytest

from src.shutdown import DrainCoordinator


@pytest.mark.asyncio
async def test_hooks_run_in_registration_order() -> None:
    """Hooks run in the order registered, so stops precede any in-flight wait."""
    coordinator = DrainCoordinator()
    calls: list[str] = []

    coordinator.register("scheduler", lambda: calls.append("scheduler"))
    coordinator.register("poller", lambda: calls.append("poller"))

    async def _wait_for_in_flight() -> None:
        calls.append("in_flight_wait")

    coordinator.register("in_flight", _wait_for_in_flight)

    await coordinator.drain()

    assert calls == ["scheduler", "poller", "in_flight_wait"]


@pytest.mark.asyncio
async def test_sync_and_async_hooks_both_supported() -> None:
    """Existing sync ``stop()`` functions register unchanged alongside async ones."""
    coordinator = DrainCoordinator()
    calls: list[str] = []

    async def _async_hook() -> None:
        await asyncio.sleep(0)
        calls.append("async")

    coordinator.register("sync", lambda: calls.append("sync"))
    coordinator.register("async", _async_hook)

    await coordinator.drain()

    assert calls == ["sync", "async"]


@pytest.mark.asyncio
async def test_drain_runs_hooks_only_once() -> None:
    """A signal-initiated drain followed by lifespan shutdown must not double-stop.

    APScheduler raises if shut down twice, so a second pass over the hooks would
    turn an ordinary shutdown into a logged error.
    """
    coordinator = DrainCoordinator()
    calls: list[str] = []
    coordinator.register("scheduler", lambda: calls.append("scheduler"))

    await coordinator.drain()
    await coordinator.drain()
    await coordinator.wait()

    assert calls == ["scheduler"]


@pytest.mark.asyncio
async def test_failing_hook_does_not_strand_later_hooks() -> None:
    """One subsystem failing to stop must not leave the rest running."""
    coordinator = DrainCoordinator()
    calls: list[str] = []

    def _boom() -> None:
        calls.append("boom")
        raise RuntimeError("stop failed")

    coordinator.register("boom", _boom)
    coordinator.register("after", lambda: calls.append("after"))

    await coordinator.drain()

    assert calls == ["boom", "after"]


@pytest.mark.asyncio
async def test_is_draining_flips_before_hooks_finish() -> None:
    """Readiness must report unhealthy from the moment shutdown begins.

    ``/health`` keys off ``is_draining`` so Kubernetes stops sending new work to
    a pod that is on its way out, even while it is still draining SSE streams.
    """
    coordinator = DrainCoordinator()
    observed: list[bool] = []

    async def _slow_hook() -> None:
        observed.append(coordinator.is_draining)
        await asyncio.sleep(0)

    coordinator.register("slow", _slow_hook)

    assert coordinator.is_draining is False
    await coordinator.drain()

    assert observed == [True]
    assert coordinator.is_draining is True


@pytest.mark.asyncio
async def test_begin_from_signal_schedules_drain_on_bound_loop() -> None:
    """SIGTERM starts the drain without running any hook inside the handler.

    ``begin_from_signal`` is called from ``signal.signal`` context, so it may
    only flip a flag and hand off to the loop.
    """
    coordinator = DrainCoordinator()
    coordinator.bind_loop(asyncio.get_running_loop())
    calls: list[str] = []
    coordinator.register("scheduler", lambda: calls.append("scheduler"))

    coordinator.begin_from_signal()

    # Flag is immediate; the hook has not run yet because control never left
    # the "signal handler".
    assert coordinator.is_draining is True
    assert calls == []

    await coordinator.wait()
    assert calls == ["scheduler"]


@pytest.mark.asyncio
async def test_lifespan_wait_awaits_signal_initiated_drain() -> None:
    """Lifespan shutdown must not let the process exit mid-drain.

    Without this the bounded wait for in-flight cron runs would be pointless:
    uvicorn finishes its connection drain, lifespan shutdown returns, and the
    event loop closes while runs are still executing.
    """
    coordinator = DrainCoordinator()
    coordinator.bind_loop(asyncio.get_running_loop())
    finished = False

    async def _slow_hook() -> None:
        nonlocal finished
        await asyncio.sleep(0.05)
        finished = True

    coordinator.register("in_flight", _slow_hook)
    coordinator.begin_from_signal()

    await coordinator.wait()

    assert finished is True


@pytest.mark.asyncio
async def test_reset_makes_lifespan_re_entrant() -> None:
    """A second lifespan startup must not inherit hooks or a spent drain flag.

    The coordinator is a process singleton, so without the reset at lifespan
    startup a second run would register duplicate hooks and — because the first
    drain already set ``_drained`` — skip the second shutdown entirely.
    """
    coordinator = DrainCoordinator()
    calls: list[str] = []
    coordinator.register("first", lambda: calls.append("first"))
    await coordinator.drain()
    assert calls == ["first"]

    coordinator.reset()
    assert coordinator.is_draining is False

    coordinator.register("second", lambda: calls.append("second"))
    await coordinator.drain()

    assert calls == ["first", "second"]


@pytest.mark.asyncio
async def test_begin_from_signal_without_loop_defers_to_wait() -> None:
    """A signal before the loop is bound still drains via lifespan shutdown."""
    coordinator = DrainCoordinator()
    calls: list[str] = []
    coordinator.register("scheduler", lambda: calls.append("scheduler"))

    coordinator.begin_from_signal()
    assert coordinator.is_draining is True
    assert calls == []

    await coordinator.wait()
    assert calls == ["scheduler"]
