"""Build the Conductor App Home view using Block Kit."""

from src.config.agent_registry import build_app_home_agent_blocks

from ...settings import settings


def build_app_home_view() -> dict:
    """Return the Block Kit payload for the Conductor App Home tab.

    The "Available Agents" section is generated from the central agent registry
    (``src/config/agent_registry.py``).  Adding a new agent there automatically
    adds it here — no manual edits needed.

    The "Request access" button and footer link are rendered only when
    ``settings.SLACK_ACCESS_REQUEST_URL`` is non-empty, so the view degrades
    gracefully in environments where the URL is not configured.
    """
    access_url: str = settings.SLACK_ACCESS_REQUEST_URL

    blocks: list[dict] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": ":sparkles: Conductor — Your Slack Automation Assistant",
                "emoji": True,
            },
        },
        {
            "type": "context",
            "elements": [
                {"type": "mrkdwn", "text": ":office: Installed on *Your Org*"}
            ],
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "Conductor is an intelligent automation assistant designed to simplify how "
                    "teams interact with *business rules*, *APIs*, and *databases* \u2014 "
                    "directly from Slack.\n\n"
                    "Powered by AI, Conductor acts as an *operational agent* for developers, "
                    "analysts, and ops teams, turning chat into a *command center* for "
                    "automation, data, and system orchestration."
                ),
            },
        },
        {"type": "divider"},
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": ":robot_face: Available Agents",
                "emoji": True,
            },
        },
        *build_app_home_agent_blocks(),
        {"type": "divider"},
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "Get started",
                "emoji": True,
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    ":one: *DM me* for a private conversation.\n"
                    ":two: *@mention me* in any channel I'm in.\n"
                    ":three: Open the *Messages* tab to chat with my assistant."
                ),
            },
        },
    ]

    if access_url:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": ":memo: Request access",
                            "emoji": True,
                        },
                        "url": access_url,
                        "style": "primary",
                        "action_id": "open_access_request",
                    }
                ],
            }
        )
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": (
                            f":link: <{access_url}|Access request form>"
                            "  \u00b7  :house: Installed on *Your Org*"
                        ),
                    }
                ],
            }
        )
    else:
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": ":house: Installed on *Your Org*"}
                ],
            }
        )

    return {"type": "home", "blocks": blocks}
