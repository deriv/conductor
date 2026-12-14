"""Views registration (no modal views currently)."""

from slack_bolt import App

from .app_home_builder import build_app_home_view

__all__ = ["build_app_home_view"]


def register(app: App) -> None:
    """Register view listeners.  No modal views are active at this time."""
