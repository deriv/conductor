"""Action listener registration."""

from slack_bolt import App

from .access_request import handle_access_request_action
from .confirmation import handle_confirmation_action
from .feedback import handle_feedback
from .stop_agent import handle_stop_agent
from .stop_cron_job import handle_stop_cron_job


def register(app: App) -> None:
    """Register all action listeners."""
    app.action("stop_agent")(handle_stop_agent)
    app.action("stop_cron_job")(handle_stop_cron_job)
    app.action("feedback")(handle_feedback)
    app.action("access_request_approve")(handle_access_request_action)
    app.action("access_request_deny")(handle_access_request_action)
    app.action("access_request_grant")(handle_access_request_action)
    app.action("orchestrator_confirm")(handle_confirmation_action)
    app.action("orchestrator_cancel")(handle_confirmation_action)
