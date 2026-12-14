"""Slash command listener registration."""

from slack_bolt import App

from src.config.settings import settings

from .help import handle_help_command


def register(app: App) -> None:
    """Register all slash command listeners."""
    app.command(settings.SLACK_HELP_COMMAND)(handle_help_command)
