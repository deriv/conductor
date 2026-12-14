"""Handle orchestrator confirmation button actions (Confirm / Cancel).

When the Slack orchestrator agent asks the user for confirmation with
"Yes" / "Confirm" (plain text), the event handler detects this and appends
interactive block buttons below the agent reply.  This module handles the
button click: it updates the button message to show which choice was made
and then feeds the decision back to the agent as a new user message so the
orchestrator can proceed (or stop) accordingly.
"""

from __future__ import annotations

import json

from src.logging import get_logger

from ...deps import get_deps

logger = get_logger(__name__)

# Action IDs registered in the Slack app.
_CONFIRM_ACTION_ID = "orchestrator_confirm"
_CANCEL_ACTION_ID = "orchestrator_cancel"

# Text sent back to the agent when each button is clicked.
_CONFIRM_AGENT_TEXT = "Yes"
_CANCEL_AGENT_TEXT = "Cancel"


def _parse_meta(action: dict) -> dict:
    """Decode the JSON payload stored in the button's ``value`` field."""
    raw_value = action.get("value", "{}")
    try:
        return json.loads(raw_value)
    except (json.JSONDecodeError, TypeError):
        return {}


def handle_confirmation_action(ack, body, client, **kwargs) -> None:
    """Forward the user's Confirm/Cancel decision to the orchestrator agent.

    Registered for both ``orchestrator_confirm`` and ``orchestrator_cancel``
    action IDs.  The handler:

    1. ``ack()`` immediately (Slack requires acknowledgement within 3 s —
       and Bolt only transmits the Socket Mode ack once this listener
       returns).
    2. Defers everything slow to the handler's dispatch pool: updating the
       button message to show the decision (and remove the buttons), then
       triggering a new agent run with "Yes" or "Cancel" so the orchestrator
       can proceed or stop, exactly as if the user had typed it.
    """
    ack()
    get_deps().handler.dispatch_async(
        _process_confirmation_action, body=body, client=client
    )


def _process_confirmation_action(body, client) -> None:
    """Dispatch-pool stage of the confirmation action (all slow I/O)."""
    actions = body.get("actions", [])
    if not actions:
        return

    action = actions[0]
    action_id = action.get("action_id", "")
    meta = _parse_meta(action)

    channel_id = meta.get("channel_id", "")
    thread_ts = meta.get("thread_ts", "")
    user_id = body.get("user", {}).get("id", "")
    team_id = body.get("team", {}).get("id", "")

    if not channel_id or not thread_ts:
        logger.warning("confirmation_action_missing_metadata", action_id=action_id)
        return

    # Determine the decision and the text to send to the agent.
    if action_id == _CONFIRM_ACTION_ID:
        decision_text = _CONFIRM_AGENT_TEXT
        replacement_blocks = [
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"✅ Confirmed by <@{user_id}>",
                    }
                ],
            }
        ]
        replacement_fallback = "Confirmed."
    else:
        decision_text = _CANCEL_AGENT_TEXT
        replacement_blocks = [
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"❌ Cancelled by <@{user_id}>",
                    }
                ],
            }
        ]
        replacement_fallback = "Cancelled."

    # Update the button message to remove the buttons and show the decision.
    message_ts = body.get("message", {}).get("ts", "")
    if message_ts:
        try:
            client.chat_update(
                channel=channel_id,
                ts=message_ts,
                text=replacement_fallback,
                blocks=replacement_blocks,
            )
        except Exception as exc:
            logger.warning("failed_to_update_confirmation_message", error=exc)

    # Trigger a new agent run with the decision text.
    try:
        deps = get_deps()
        deps.handler.handle_confirmation_action(
            channel_id=channel_id,
            thread_ts=thread_ts,
            user_id=user_id,
            team_id=team_id,
            decision_text=decision_text,
        )
    except Exception as exc:
        logger.error("failed_to_trigger_confirmation_agent_run", error=exc)
        # Post a fallback message so the user knows something went wrong.
        try:
            client.chat_postMessage(
                channel=channel_id,
                thread_ts=thread_ts,
                text=f"Sorry <@{user_id}>, I couldn't process your confirmation. "
                f'Please type "{decision_text}" instead.',
            )
        except Exception:  # nosec B110
            pass
