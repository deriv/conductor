"""Publish the Conductor App Home view when a user opens the Home tab."""

import logging

from slack_bolt import BoltContext
from slack_sdk import WebClient

from src.logging import get_logger

from ..views.app_home_builder import build_app_home_view

logger = get_logger(__name__)


def handle_app_home_opened(
    client: WebClient,
    context: BoltContext,
    event: dict,
    logger: logging.Logger = logger,
    **kwargs,
) -> None:
    """Publish the App Home tab view when a user opens Conductor's Home tab."""
    if event.get("tab") != "home":
        return
    try:
        client.views_publish(user_id=context.user_id, view=build_app_home_view())
    except Exception as e:
        logger.exception(f"Failed to publish App Home: {e}")
