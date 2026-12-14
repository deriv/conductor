"""The bughunt agent may post without approval on cron runs, and only then.

The guard is prompt text driven by ADK's session-state injection, so this runs
the real prompt through the real injector. Importing ``bughunt_agent.agent``
would build the whole agent at import time, so the repo substitution it performs
is mirrored here instead.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import yaml
from google.adk.utils.instructions_utils import inject_session_state

from src.cron.runner import UNATTENDED_STATE_KEY

_PROMPT = (
    Path(__file__).resolve().parents[2] / "bughunt_agent/prompts/agent_prompt.yaml"
)


def _instruction() -> str:
    prompt = yaml.safe_load(_PROMPT.read_text())["agent_instruction"]
    return prompt.replace("{bughunt_issue_repo}", "owner/repo")


def _render(state: dict) -> str:
    context = SimpleNamespace(
        _invocation_context=SimpleNamespace(
            session=SimpleNamespace(state=state), artifact_service=None
        )
    )
    return asyncio.run(inject_session_state(_instruction(), context))


def test_flag_survives_the_repo_substitution() -> None:
    """str.format() would consume this placeholder before ADK ever sees it."""
    assert f"{{{UNATTENDED_STATE_KEY}?}}" in _instruction()


def test_cron_run_is_told_it_is_unattended() -> None:
    assert "flag: `true`" in _render({UNATTENDED_STATE_KEY: "true"})


def test_interactive_run_still_requires_approval() -> None:
    rendered = _render({})
    assert "flag: ``" in rendered
    assert "mandatory before every `slack_send_message` call." in rendered


if __name__ == "__main__":
    test_flag_survives_the_repo_substitution()
    test_cron_run_is_told_it_is_unattended()
    test_interactive_run_still_requires_approval()
    print("ok")
