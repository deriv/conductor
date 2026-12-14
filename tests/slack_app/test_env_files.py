"""The local Slack process must see slack_app/.env.slackapp."""

from __future__ import annotations

import os
from pathlib import Path

from slack_app.env_files import load_slack_env


def test_slack_file_fills_token_missing_from_root_env(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / ".env"
    slack = tmp_path / ".env.slackapp"
    root.write_text("OPENAI_API_KEY=from-root\n", encoding="utf-8")
    slack.write_text(
        "OPENAI_API_KEY=from-slack\nSLACK_BOT_TOKEN=xoxb-from-file\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)

    load_slack_env(root_env=root, slack_env=slack)

    assert os.environ["OPENAI_API_KEY"] == "from-root"
    assert os.environ["SLACK_BOT_TOKEN"] == "xoxb-from-file"


def test_existing_environment_wins_over_both_files(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / ".env"
    slack = tmp_path / ".env.slackapp"
    root.write_text("SLACK_APP_TOKEN=xapp-from-root\n", encoding="utf-8")
    slack.write_text("SLACK_APP_TOKEN=xapp-from-file\n", encoding="utf-8")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-from-process")

    load_slack_env(root_env=root, slack_env=slack)

    assert os.environ["SLACK_APP_TOKEN"] == "xapp-from-process"
