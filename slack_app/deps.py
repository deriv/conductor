"""SlackDeps singleton — shared state injected at startup and consumed by listeners."""

from dataclasses import dataclass

import httpx

from .handlers.event_handler import SlackEventHandler

__all__ = ["SlackDeps", "set_deps", "get_deps"]


@dataclass
class SlackDeps:
    """Container for objects shared across all Slack event handlers."""

    handler: SlackEventHandler
    adk_base_url: str
    http_client: httpx.Client


_deps: SlackDeps | None = None


def set_deps(d: SlackDeps) -> None:
    """Store the application-wide deps.  Called once at startup."""
    global _deps
    _deps = d


def get_deps() -> SlackDeps:
    """Retrieve the application-wide deps.

    Raises:
        RuntimeError: If set_deps() has not been called yet.

    """
    if _deps is None:
        raise RuntimeError("SlackDeps not initialised; call set_deps() first")
    return _deps
