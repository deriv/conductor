"""Shared continue turn for a rolling-deploy session resume.

ADK ``Runner.run_async`` always needs a ``new_message``. Resume must not replay
the interrupted turn's original user/cron/CI prompt (duplicate tool side
effects). Slack ``/run_sse``, cron, and CI all import this module so the wording
cannot drift.
"""

from __future__ import annotations

from google.genai import types

RESUME_CONTINUE_TEXT = (
    "Your previous turn was interrupted by a deploy. Continue from where you "
    "left off. Do not repeat completed tool calls or already-streamed text."
)


def continue_content() -> types.Content:
    """User ``Content`` for a resume: continue text only, never the original prompt."""
    return types.Content(
        role="user",
        parts=[types.Part(text=RESUME_CONTINUE_TEXT)],
    )


def session_is_resumable(session: object | None) -> bool:
    """True when a resume can continue from persisted history, not an empty session."""
    events = getattr(session, "events", None) if session is not None else None
    return bool(events)
