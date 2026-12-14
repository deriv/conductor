"""Handle assistant thread context changed lifecycle events."""

from collections.abc import Callable


def handle_assistant_thread_context_changed(
    payload: dict,
    set_suggested_prompts: Callable,
) -> None:
    """Delegate to SlackEventHandler.handle_assistant_thread_context_changed."""
    from ...deps import get_deps

    get_deps().handler.handle_assistant_thread_context_changed(
        event=payload,
        set_suggested_prompts=set_suggested_prompts,
    )
