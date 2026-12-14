"""Handle the Conductor help slash command."""

from collections.abc import Callable

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)


def _automatic_pr_review_blocks() -> list[dict]:
    """Return help blocks describing automatic GitHub PR reviews."""
    lines = [
        "*Automatic pull request reviews*",
        "- Conductor can review every new pull request in GitHub without you asking each time.",
        "- Ask the Code Reviewer to review a PR manually, or enable automatic reviews in your repo.",
        "- Ask the *Code Reviewer* how to enable automatic PR reviews for step-by-step setup instructions.",
        "- Setup requires a one-time GitHub configuration in your repository or org.",
    ]
    docs_url = settings.CODE_REVIEW_AUTOMATION_DOCS_URL.strip()
    if docs_url:
        lines.append(
            f"- See the setup guide: <{docs_url}|Enable automatic code review>"
        )
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "\n".join(lines),
            },
        }
    ]


def build_help_blocks() -> list[dict]:
    """Return the Block Kit payload shown by the help slash command."""
    return [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "Conductor help",
                "emoji": True,
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "Conductor is your AI assistant in Slack. Ask questions in everyday "
                    "language — just describe what you need."
                ),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*How to start*\n"
                    "- Send Conductor a direct message for a private chat.\n"
                    f"- Mention `{settings.BOT_SLACK_HANDLE}` in a channel where the app is installed.\n"
                    "- Open Conductor's *Home* or *Messages* tab in Slack.\n"
                    f"- Run `{settings.SLACK_HELP_COMMAND}` anytime to see this guide again."
                ),
            },
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*What you can ask*\n"
                    "- *Learn how something works* — processes, rules, and how the "
                    "platform behaves.\n"
                    "- *Look into a problem* — stuck orders, errors, outages, or "
                    "unusual activity.\n"
                    "- *Get a summary* — activity or status over a date range.\n"
                    "- *Set up regular updates* — daily or weekly reports sent "
                    "automatically.\n"
                    "- *Request a change* — updates to rules or workflows, when your "
                    "access allows."
                ),
            },
        },
        {"type": "divider"},
        *_automatic_pr_review_blocks(),
        {"type": "divider"},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*Automatic issue to PR (GitHub)*\n"
                    "- Enable the shared workflow in your repo, then label an issue "
                    "`conductor-fix` to have Conductor implement the fix and open a PR "
                    "automatically.\n"
                    "- Install the Conductor GitHub App on your org and add org Actions secrets "
                    "`CONDUCTOR_GITHUB_APP_ID` / `CONDUCTOR_GITHUB_APP_PRIVATE_KEY`.\n"
                    "- Setup guide: "
                    f"<{settings.ISSUE_TO_PR_SHARED_WORKFLOW_DOC_URL}|"
                    "issue-to-pr shared workflow>\n"
                    "- For a step-by-step walkthrough, ask Conductor to *set up automatic "
                    "issue-to-PR* for your repo — you'll be routed to the Issue-to-PR "
                    "agent with the full setup guide."
                ),
            },
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*Example questions*\n"
                    '- "How does the signup process work?"\n'
                    '- "Summarize signups over the last 7 days"\n'
                    '- "Help me understand why a checkout might be stuck"\n'
                    '- "Send me a daily summary every weekday morning at 9am"\n'
                    '- "What do we know about yesterday\'s service disruption?"'
                ),
            },
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*Tips*\n"
                    "- Ask naturally, as if messaging a helpful colleague.\n"
                    "- Share reference numbers, links, or screenshots when you have them.\n"
                    "- Tap *Stop* if you want to cancel a response in progress.\n"
                    "- Use the feedback buttons to say whether an answer was helpful.\n"
                    "- Available options may vary based on your access level."
                ),
            },
        },
    ]


def handle_help_command(
    ack: Callable[[dict], object],
    command: dict | None = None,
    **kwargs: object,
) -> None:
    """Acknowledge the help slash command with an ephemeral usage guide."""
    command = command or {}
    logger.info(
        "help_slash_command_received",
        user_id=command.get("user_id"),
        channel_id=command.get("channel_id"),
    )
    ack(
        {
            "response_type": "ephemeral",
            "text": "Conductor help",
            "blocks": build_help_blocks(),
        }
    )
