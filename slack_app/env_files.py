"""Load Slack bot env files before settings are read.

Compose injects ``slack_app/.env.slackapp`` into the slack-bot container.
A local ``python -m slack_app.app`` process has to load that file itself,
because application settings only read the repo-root ``.env``.
"""

from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def load_slack_env(
    root_env: Path | None = None,
    slack_env: Path | None = None,
) -> None:
    """Load ``.env``, then fill any still-unset keys from the Slack env file.

    Existing process environment variables are left alone. Keys already set
    from ``.env`` are also left alone, so a placeholder in the Slack file
    cannot replace a real value from the root file.
    """
    root = _PACKAGE_ROOT / ".env" if root_env is None else root_env
    slack = (
        _PACKAGE_ROOT / "slack_app" / ".env.slackapp"
        if slack_env is None
        else slack_env
    )
    load_dotenv(root, override=False)
    load_dotenv(slack, override=False)
