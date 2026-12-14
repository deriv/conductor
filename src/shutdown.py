"""Graceful-shutdown ("drain") coordination for the ADK server.

Why this exists — the pod-overlap problem
-----------------------------------------
``conductor-server`` rolls out with ``maxSurge: 1 / maxUnavailable: 0``. An old pod
that kept ``/run_sse`` open for hours next to the new replica would double-fire
every cron job and double-poll Slack: those background singletons have no lease.
So shutdown is split in two:

* **Drain (this module), at SIGTERM.** Stop everything that *originates* new
  work, then wait a bounded time for work already in flight. Registered hooks
  run in registration order. uvicorn's ``timeout_graceful_shutdown`` (see
  :data:`GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS`) then closes in-flight SSE so the
  Slack bot can resume on the new pod instead of waiting out a long grace
  period.
* **Teardown (lifespan shutdown), after the HTTP drain.** Release shared
  resources that in-flight requests still depend on — the BigQuery client, the
  Cloudflare JWKS refresher.

The drain is kicked off by :class:`DrainingUvicornServer`, which hooks
uvicorn's own signal handling. Lifespan shutdown then awaits the same drain via
:meth:`DrainCoordinator.wait`, so a drain that is still waiting on in-flight
cron runs when the HTTP drain finishes is not cut short, and a process that
exits without ever receiving a signal still drains exactly once.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from types import FrameType

import uvicorn

from src.logging import get_logger

logger = get_logger(__name__)

# Shared bound for uvicorn's HTTP connection drain *and* CronSchedulerService.drain
# on SIGTERM. Slack `/run_sse` clients reconnect as a session resume after this
# window; in-flight cron is released for the new replica to continue. Keep in
# lockstep with the process manager's stop timeout (this value plus a short
# buffer, about 60s, is enough for the HTTP drain and in-flight cron handoff).
GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 15.0

# A drain hook may be sync or async; both are supported so callers can register
# existing ``stop()`` functions unchanged.
DrainHook = Callable[[], Awaitable[None] | None]


def build_draining_uvicorn_config(
    app: object, *, host: str, port: int
) -> uvicorn.Config:
    """Uvicorn config that force-closes leftover SSE after SIGTERM.

    ``timeout_graceful_shutdown`` is what makes a rolling deploy *handoff* rather
    than wait: the Slack bot sees the drop and resumes on the new pod.
    """
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
    )


class DrainCoordinator:
    """Runs registered shutdown hooks exactly once, starting at SIGTERM.

    Not thread-safe by design: every method is called either from the event
    loop thread or from a signal handler running in that same thread, and
    :meth:`begin_from_signal` hands off to the loop rather than touching hook
    state itself.
    """

    def __init__(self) -> None:
        """Initialise an empty coordinator with no bound event loop."""
        self._hooks: list[tuple[str, DrainHook]] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._draining = False
        self._drained = False
        self._drain_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Record the loop a signal handler should schedule the drain onto."""
        self._loop = loop

    def register(self, name: str, hook: DrainHook) -> None:
        """Register *hook* to run during the drain, after already-added hooks.

        Order matters: register "stop producing new work" hooks (schedulers,
        pollers) before any hook that *waits* for in-flight work, so the wait
        does not hold back the stops.

        Args:
            name: Identifier used in drain log lines.
            hook: Sync or async zero-argument callable.

        """
        self._hooks.append((name, hook))

    @property
    def is_draining(self) -> bool:
        """Whether shutdown has begun (readiness should report unhealthy)."""
        return self._draining

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    def begin_from_signal(self) -> None:
        """Start the drain from a signal handler.

        Safe to call from ``signal.signal`` context: it only flips a flag and
        schedules work onto the bound loop, so no hook runs inside the handler.
        Repeat calls (e.g. a second SIGTERM) are ignored.
        """
        if self._draining:
            return
        self._draining = True
        loop = self._loop
        if loop is None or loop.is_closed():
            # Nothing to schedule onto — lifespan shutdown will run the hooks
            # synchronously via wait() instead.
            logger.warning("drain_signal_received_without_event_loop")
            return
        loop.call_soon_threadsafe(self._spawn_drain_task)

    def _spawn_drain_task(self) -> None:
        """Create the drain task on the loop (idempotent)."""
        if self._drain_task is None and not self._drained:
            self._drain_task = asyncio.create_task(self.drain())

    async def drain(self) -> None:
        """Run every registered hook once, in registration order.

        A hook that raises is logged and skipped: one failing subsystem must
        not strand the others in a running state.
        """
        if self._drained:
            return
        self._drained = True
        self._draining = True
        logger.info("drain_started", hook_count=len(self._hooks))
        for name, hook in self._hooks:
            try:
                result = hook()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("drain_hook_failed", hook=name)
            else:
                logger.info("drain_hook_completed", hook=name)
        logger.info("drain_completed")

    async def wait(self) -> None:
        """Await the drain, starting one if no signal has arrived.

        Called from lifespan shutdown so the process does not exit while a
        signal-initiated drain is still waiting on in-flight work.
        """
        task = self._drain_task
        if task is not None:
            await task
            return
        await self.drain()

    def reset(self) -> None:
        """Drop all hooks and drain state.

        Called at the start of lifespan startup so a process that runs lifespan
        more than once (test clients, any future multi-app host) re-registers
        into a clean coordinator instead of accumulating duplicate hooks and
        inheriting a ``_drained`` flag that would make the second shutdown a
        no-op.
        """
        self._hooks.clear()
        self._loop = None
        self._draining = False
        self._drained = False
        self._drain_task = None


_coordinator = DrainCoordinator()


def get_drain_coordinator() -> DrainCoordinator:
    """Return the process-wide drain coordinator."""
    return _coordinator


class DrainingUvicornServer(uvicorn.Server):
    """uvicorn server that starts the drain the moment a signal arrives.

    ``uvicorn.Server.handle_exit`` is the signal handler uvicorn installs for
    SIGTERM/SIGINT; it sets ``should_exit``, after which uvicorn closes the
    listening socket and waits up to ``timeout_graceful_shutdown`` (see
    :func:`build_draining_uvicorn_config`) for open connections to finish, then
    force-closes the rest. Overriding it lets the background-singleton drain
    start *alongside* that wait.
    """

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        """Kick off the drain, then defer to uvicorn's own exit handling."""
        get_drain_coordinator().begin_from_signal()
        super().handle_exit(sig, frame)
