"""Background sync listener for agent knowledge-base callbacks.

Mirrors the ``CoreBrainListener`` poll + notify pattern so that agent
``before_model`` callbacks never block an LLM request while waiting for a
DB/repo sync to complete.

Usage::

    from src.callbacks.background_sync import BackgroundSyncListener


    def _do_sync():
        # ... call update_database(), clear cache, etc.
        ...


    bg = BackgroundSyncListener(
        sync_fn=_do_sync,
        interval_seconds=300,
        thread_name="my-agent-db-sync",
    )
    bg.start()  # starts the background poll thread once


    def before_model_callback(callback_context, llm_request):
        bg.notify_activity()  # non-blocking, idempotent; returns instantly
        return None
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from src.logging import get_logger

logger = get_logger(__name__)


class BackgroundSyncListener:
    """Periodic + event-driven background sync runner.

    Design
    ------
    * A single daemon **poll thread** runs ``sync_fn()`` on a schedule and
      whenever ``notify_activity()`` is called, coalescing bursts.
    * ``notify_activity()`` sets a ``_dirty`` flag — it never spawns threads
      or blocks. Rapid back-to-back calls (e.g. one per LLM turn) are
      collapsed into a single sync at the next wake-up. (CWE-400)
    * ``_sync_lock`` prevents concurrent ``sync_fn()`` executions.
    * ``_start_lock`` makes ``start()`` race-free. (CWE-362)
    * The first sync is **deferred** until the first interval expires or
      ``notify_activity()`` fires — whichever comes first. This avoids
      colliding with agent-startup DB initialisation.
    * All errors inside ``sync_fn()`` are caught and logged; they never
      propagate to the ``before_model`` callback or the ADK runner.
    * Callers should register ``bg.stop`` with ``atexit`` (done in each
      factory) so the poll thread is cleaned up at process exit.
    """

    def __init__(
        self,
        sync_fn: Callable[[], None],
        interval_seconds: int,
        thread_name: str,
    ) -> None:
        self._sync_fn = sync_fn
        self._interval = max(5, int(interval_seconds))
        self._name = thread_name
        # _stop: signals the poll thread to exit
        self._stop = threading.Event()
        # _dirty: set by notify_activity() to wake the poll thread early
        self._dirty = threading.Event()
        # _sync_lock: prevents concurrent sync_fn() executions
        self._sync_lock = threading.Lock()
        # _start_lock: prevents TOCTOU race in start()
        self._start_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _sync_safe(self) -> None:
        """Run ``sync_fn`` under ``_sync_lock``; log but never raise."""
        try:
            with self._sync_lock:
                self._sync_fn()
        except Exception:
            logger.exception("BackgroundSyncListener sync crashed: %s", self._name)

    def _poll_loop(self) -> None:
        """Poll loop: defer first sync, then wake on interval or dirty flag."""
        # Defer the first sync: wait for the interval to expire OR for
        # notify_activity() to signal early. This prevents a sync from
        # firing at agent-creation time before databases are ready.
        self._dirty.wait(timeout=self._interval)

        while not self._stop.is_set():
            # Consume the dirty signal before syncing so any notify_activity()
            # calls that arrive during the sync are not lost — they re-set
            # the flag and wake the next wait immediately.
            self._dirty.clear()
            self._sync_safe()
            # Wait for the next interval or an early wake-up.
            self._dirty.wait(timeout=self._interval)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def notify_activity(self) -> None:
        """Signal that a sync is needed. Returns instantly, never spawns threads.

        Sets a ``_dirty`` flag that wakes the poll thread early. Multiple
        rapid calls are coalesced — if a sync is already running, the flag
        stays set so the poll thread runs one more sync as soon as the
        current one completes.

        Safe to call from any thread, including ADK callback contexts.
        """
        self._dirty.set()

    def start(self) -> None:
        """Start the background poll thread (idempotent, race-free).

        Uses ``_start_lock`` to prevent two concurrent callers from
        both passing the liveness check and spawning duplicate threads.
        Safe to call multiple times; only one poll thread runs at a time.
        """
        with self._start_lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._dirty.clear()
            self._thread = threading.Thread(
                target=self._poll_loop,
                name=self._name,
                daemon=True,
            )
            self._thread.start()
        logger.info(
            "BackgroundSyncListener started: %s (interval=%ss)",
            self._name,
            self._interval,
        )

    def stop(self, wait: bool = True) -> None:
        """Stop the poll thread gracefully.

        Sets both ``_stop`` and ``_dirty`` so the poll thread wakes
        immediately from any ``_dirty.wait()`` call rather than sleeping
        for up to ``interval_seconds``. When *wait* is True (the default),
        blocks up to 15 s for the thread to exit. Pass ``wait=False`` when
        the caller must not block — the poll thread is daemon, so it cannot
        keep the process alive.
        """
        self._stop.set()
        self._dirty.set()  # wake _dirty.wait() immediately
        if wait and self._thread and self._thread.is_alive():
            self._thread.join(timeout=15.0)
        self._thread = None
        # ponytail: stop() is registered with atexit, which can run after a
        # log handler's stream (e.g. pytest's captured stdout) is already
        # closed. logging.Handler.emit() catches that internally and just
        # prints a "Logging error" traceback via handleError() -- it never
        # raises here, so a try/except around this call wouldn't help.
        # Silencing raiseExceptions for this one best-effort status log is
        # the standard way to avoid that shutdown-time noise.
        previous_raise = logging.raiseExceptions
        logging.raiseExceptions = False
        try:
            logger.info("backgroundsynclistener_stopped", name=self._name)
        finally:
            logging.raiseExceptions = previous_raise
