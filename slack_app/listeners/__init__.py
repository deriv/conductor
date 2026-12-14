"""Top-level listener registration — wires events, actions, and views into the Bolt App."""

from slack_bolt import App

from . import actions, commands, events, views


def register_listeners(app: App) -> None:
    """Register all Slack command, event, action, and view listeners."""
    commands.register(app)
    events.register(app)
    actions.register(app)
    views.register(app)
