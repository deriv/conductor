"""Start/stop Core Brain Slack archive listener for FastAPI app lifespans."""

from __future__ import annotations

from core_brain.listener import (
    CoreBrainListener,
    get_core_brain_listener,
    set_core_brain_listener,
)


def startup_core_brain_listener() -> None:
    """Create the process-global listener and start its background poll thread."""
    listener = CoreBrainListener()
    set_core_brain_listener(listener)
    listener.start()


def shutdown_core_brain_listener() -> None:
    """Stop the listener and clear the process-global reference."""
    listener = get_core_brain_listener()
    if listener is not None:
        listener.stop()
    set_core_brain_listener(None)
