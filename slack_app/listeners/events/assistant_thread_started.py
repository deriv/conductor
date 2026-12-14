"""Handle assistant thread started lifecycle events."""

from collections.abc import Callable


def handle_assistant_thread_started(
    payload: dict,
    say: Callable,
    set_suggested_prompts: Callable,
) -> None:
    """Delegate to SlackEventHandler.handle_assistant_thread_started."""
    from ...deps import get_deps

    get_deps().handler.handle_assistant_thread_started(
        event=payload,
        say=say,
        set_suggested_prompts=set_suggested_prompts,
    )
