"""Event listener registration."""

from slack_bolt import App, Assistant

from src.logging import get_logger

from ...deps import get_deps
from .app_home_opened import handle_app_home_opened
from .app_mention import handle_app_mention
from .assistant_thread_context_changed import handle_assistant_thread_context_changed
from .assistant_thread_started import handle_assistant_thread_started
from .channel_created import handle_channel_created
from .message import handle_message

logger = get_logger(__name__)


def register(app: App) -> None:
    """Register all event listeners with the Bolt App."""
    assistant = Assistant()

    @assistant.thread_started
    def _thread_started(say, set_suggested_prompts, payload, **kwargs) -> None:
        # chat.postMessage (welcome) and set_suggested_prompts are slow Slack
        # API calls; keep them off the listener thread so the ack is instant.
        get_deps().handler.dispatch_async(
            handle_assistant_thread_started, payload, say, set_suggested_prompts
        )

    @assistant.thread_context_changed
    def _thread_context_changed(set_suggested_prompts, payload, **kwargs) -> None:
        get_deps().handler.dispatch_async(
            handle_assistant_thread_context_changed, payload, set_suggested_prompts
        )

    @assistant.user_message
    def _user_message(
        say, set_status, set_title, payload, context=None, **kwargs
    ) -> None:
        # The Assistant middleware acks around this listener; dedupe Slack
        # re-deliveries and defer the slow path (auth, run submission) to the
        # dispatch pool so the ack goes out immediately.
        handler = get_deps().handler
        key = handler.event_dedupe_key(kwargs.get("body"), payload)
        if not handler.mark_event_seen(key):
            logger.info("slack_duplicate_event_dropped", event_key=key)
            return
        team_id = (context or {}).get("team_id", "")
        handler.dispatch_async(
            handler.handle_assistant_user_message,
            payload,
            say,
            set_status,
            set_title,
            team_id,
        )

    app.use(assistant)
    app.event("app_mention")(handle_app_mention)
    app.event("message")(handle_message)
    app.event("app_home_opened")(handle_app_home_opened)
    app.event("channel_created")(handle_channel_created)
