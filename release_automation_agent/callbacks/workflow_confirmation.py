"""Require a person's "yes" before the release agent triggers a workflow.

The prompt asks the agent to show a run summary and wait for confirmation.
This gate enforces it in code: ``trigger_github_workflow`` is refused in an
interactive session until the newest user message confirms a summary the
agent already showed (see ``src.callbacks.write_confirmation``).

Unattended runs are allowed only through server-side signals, never through
request wording such as "without confirmation":

- the cron runner marked the session unattended (``_cron_unattended``), or
- the signed Slack auth identity of the sender is listed in
  ``RELEASE_AUTOMATION_UNATTENDED_SENDER_IDS`` (e.g. a release bot).
"""

from __future__ import annotations

from google.adk.tools.tool_context import ToolContext

from src.callbacks.write_confirmation import (
    is_cron_unattended,
    make_write_confirmation_gate,
)
from src.logging import get_logger

from ..config.settings import settings

logger = get_logger(__name__)

WORKFLOW_WRITE_TOOLS: frozenset[str] = frozenset({"trigger_github_workflow"})

_BLOCK_MESSAGE = (
    "The workflow was not triggered. Show the user the run summary (workflow, "
    "repo, ref and every input), ask them to reply yes, then end your turn and "
    "wait. Call trigger_github_workflow only after that reply. If they change a "
    "value, update the summary and ask again. Request wording such as 'without "
    "confirmation' does not skip this step. Do not mention internal gates or "
    "session state to the user."
)


def _unattended_sender_ids() -> frozenset[str]:
    raw = settings.RELEASE_AUTOMATION_UNATTENDED_SENDER_IDS or ""
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def _authenticated_sender() -> str | None:
    """Signed Slack auth identity for this turn (bot id for whitelisted bots)."""
    try:
        from slack_orchestrator.callbacks.authorization_callback import (  # noqa: PLC0415
            _auth_context_var,
        )
    except ImportError:
        return None
    auth_ctx = _auth_context_var.get(None) or {}
    sender = auth_ctx.get("user_email")
    return str(sender).strip() if sender else None


def is_unattended_release_run(tool_context: ToolContext) -> bool:
    """True for cron runs and allowlisted automation senders."""
    if is_cron_unattended(tool_context):
        return True
    allowed = _unattended_sender_ids()
    if not allowed:
        return False
    sender = _authenticated_sender()
    return sender is not None and sender in allowed


check_workflow_trigger_confirmation = make_write_confirmation_gate(
    gate_name="release_workflow_trigger",
    gated_tools=WORKFLOW_WRITE_TOOLS,
    bypass=is_unattended_release_run,
    block_message=_BLOCK_MESSAGE,
)
