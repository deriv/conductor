"""Tests for BackgroundSyncListener, focused on shutdown-time behavior."""

import logging

from src.callbacks.background_sync import BackgroundSyncListener


def test_stop_is_a_noop_when_never_started() -> None:
    """stop() must be safe to call even if start() was never called."""
    bg = BackgroundSyncListener(
        sync_fn=lambda: None, interval_seconds=5, thread_name="t"
    )

    bg.stop()  # nosec: no exception expected

    assert bg._thread is None  # nosec  # noqa: SLF001


def test_stop_restores_raise_exceptions_even_if_logging_fails(monkeypatch) -> None:
    """stop()'s best-effort status log must not leak logging.raiseExceptions=False.

    Regression test for a shutdown-time "Logging error" traceback: stop() is
    registered with atexit, so its final log call can fire after a handler's
    stream is already closed. logging silently swallows that internally
    (it never raises to our caller), so stop() disables ``raiseExceptions``
    around the call to suppress the noisy traceback -- this checks that gets
    restored afterward regardless of whether logging actually failed.
    """
    logging.raiseExceptions = True
    bg = BackgroundSyncListener(
        sync_fn=lambda: None, interval_seconds=5, thread_name="t"
    )

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise ValueError("I/O operation on closed file.")

    monkeypatch.setattr(
        "src.callbacks.background_sync.logger.info", _boom, raising=False
    )

    try:
        bg.stop()
    except ValueError:
        pass  # logger.info() raising directly is also fine; just check restore below

    assert logging.raiseExceptions is True  # nosec


def test_stop_without_wait_does_not_join() -> None:
    """wait=False must return immediately even if the poll thread is busy.

    The Core OpenAPI syncer uses this so drain/event-loop shutdown is not
    frozen for up to 15s behind a 1.6MB GitHub download.
    """
    bg = BackgroundSyncListener(
        sync_fn=lambda: None, interval_seconds=5, thread_name="t"
    )
    joined: list[float | None] = []

    class _BusyThread:
        def is_alive(self) -> bool:
            return True

        def join(self, timeout: float | None = None) -> None:
            joined.append(timeout)

    bg._thread = _BusyThread()  # noqa: SLF001
    bg.stop(wait=False)
    assert joined == []  # nosec
    assert bg._thread is None  # nosec  # noqa: SLF001

    bg._thread = _BusyThread()  # noqa: SLF001
    bg.stop(wait=True)
    assert joined == [15.0]  # nosec
