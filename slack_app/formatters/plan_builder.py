"""Builds a Slack Block Kit plan block from agent reasoning and intermediary messages.

Keeps all plan-block state and logic out of the event handler.  The handler
calls a small set of methods as SSE events arrive; at the end it calls
``build_blocks()`` to get the finished payload for ``send_plan_block()``.

Typical usage::

    plan = PlanBuilder()

    # Anthropic extended-thinking chunks (may arrive as many small pieces)
    plan.buffer_thinking("I need to figure out which agent handles this…")
    plan.buffer_thinking("…the business_rules_orchestrator looks right.")

    # Turn whatever has been buffered so far into a "Thinking" step
    plan.flush_thinking()

    # Each discrete intermediary agent message becomes its own step
    plan.add_intermediary_step("Routing query to the Business Rules Orchestrator.")
    plan.add_intermediary_step("Delegating to the read-only rules agent for lookup.")
    plan.add_intermediary_step("Found Nepal in the country list. Checking TIN rules.")

    # Flush the thinking buffer into a task at the end
    plan.flush_remaining()

    # Get the final Block Kit payload
    blocks = plan.build_blocks()
"""

from __future__ import annotations

import re
from typing import Any

# Strips internal context-trimming annotations that the model may echo verbatim.
# Two legacy formats existed before the fix in error_handling._convert_to_text_only:
#   1. "[Tool called: <name> with arguments: {...}]"   (function_call)
#   2. "[Tool <name> result: {...}]"                   (function_response)
# Also strips "[Summarized]: ..." markers injected by _summarize_conversation_with_llm
# that the model could copy into visible intermediary text.
# All three are internal history-compression artefacts, never intended for users.
_TOOL_ANNOTATION_RE = re.compile(
    r"\[Tool (?:called:[^\]]*|[^\]\s]+ result:[^\]]*)\]"
    r"|\[Summarized\]:[^\n]*",
    re.DOTALL,
)


def _rich_text(text: str) -> dict[str, Any]:
    """Return a minimal Slack ``rich_text`` block for the given plain text."""
    return {
        "type": "rich_text",
        "elements": [
            {
                "type": "rich_text_section",
                "elements": [{"type": "text", "text": text}],
            }
        ],
    }


def _derive_title(text: str, max_len: int = 80) -> str:
    """Return a short title from the first non-empty line of *text*.

    Truncates to *max_len* characters and appends ``…`` if needed.
    """
    first_line = text.strip().splitlines()[0].strip() if text.strip() else text.strip()
    if len(first_line) <= max_len:
        return first_line
    return first_line[: max_len - 1] + "…"


class PlanBuilder:
    """Accumulates agent reasoning into a Slack Block Kit plan block.

    Two types of content are tracked:

    * **Thinking** — Anthropic extended-thinking chunks (``thought=True``).
      These arrive as many small streaming pieces, so they are buffered and
      each burst is flushed into one "Thinking" step at the point it happened,
      keeping the plan compact while preserving the order of the run.

    * **Intermediary steps** — discrete text messages from orchestrator/
      sub-agents while tool calls are pending.  Each message becomes its own
      completed task so the user can see the agent's step-by-step reasoning.

    All state lives here so that ``event_handler.py`` stays clean.
    """

    # Maximum characters stored in the ``details`` field of a task.
    MAX_DETAILS_CHARS: int = 1500
    # Slack plan block hard limit — never exceed this many tasks.
    MAX_TASKS: int = 50

    def __init__(self) -> None:
        self._tasks: list[dict[str, Any]] = []
        self._thinking_buffer: list[str] = []
        self._task_counter: int = 0
        self._in_progress_task_id: str | None = None

    # ── public API ────────────────────────────────────────────────────────────

    def buffer_thinking(self, text: str) -> None:
        """Accumulate an Anthropic extended-thinking chunk (``thought=True``).

        Chunks are merged into one "Thinking" task by the next
        ``flush_thinking()`` — directly, or via ``add_intermediary_step()`` /
        ``flush_remaining()``.  This keeps the plan compact even when the model
        streams hundreds of tiny thinking fragments.

        Args:
            text: Raw thinking text chunk from the ADK event.

        """
        stripped = text.strip()
        if stripped:
            self._thinking_buffer.append(stripped)

    def add_intermediary_step(self, text: str) -> str | None:
        """Create a completed plan task for a discrete intermediary agent message.

        Any buffered thinking is flushed first so the reasoning that led to
        this step appears just above it.

        The task title is derived from the first line of *text* (truncated to
        80 characters); the full text is stored in the ``details`` field so
        the user can expand it.

        Args:
            text: Complete intermediary message from an orchestrator or
                sub-agent (non-thought, ``role=model``).

        Returns:
            The ``task_id`` of the newly created task, or ``None`` if *text*
            was empty and no task was created.

        """
        if not text.strip():
            return None

        # Strip any internal context-trimming annotations that the model may
        # have echoed verbatim (e.g. "[Tool called: … with arguments: …]").
        text = _TOOL_ANNOTATION_RE.sub("", text).strip()
        if not text:
            return None

        # Flush thinking first so it appears just above this step.
        self.flush_thinking()

        # Promote the previous in-progress task to complete now that a new
        # step is starting.
        if self._in_progress_task_id:
            for t in self._tasks:
                if t.get("task_id") == self._in_progress_task_id:
                    t["status"] = "complete"

        self._task_counter += 1
        task_id = f"task_{self._task_counter}"
        title = _derive_title(text)
        task: dict[str, Any] = {
            "task_id": task_id,
            "title": title,
            "status": "in_progress",
        }
        # Only add details when the text is longer than the title.
        if len(text.strip()) > len(title):
            task["details"] = _rich_text(text.strip()[: self.MAX_DETAILS_CHARS])

        self._evict_if_full()
        self._tasks.append(task)
        self._in_progress_task_id = task_id
        return task_id

    def remove_task(self, task_id: str) -> None:
        """Remove a task from the plan by its ``task_id``.

        Used to remove the last model-text task before posting the final plan,
        because that text becomes the visible reply rather than a plan step.

        Args:
            task_id: The ``task_id`` value of the task to remove.

        """
        self._tasks = [t for t in self._tasks if t.get("task_id") != task_id]
        if self._in_progress_task_id == task_id:
            self._in_progress_task_id = None

    def flush_remaining(self) -> None:
        """Flush any buffered thinking into a "Thinking" task and finalise
        any in-progress task to ``complete``.

        Call this once after the SSE loop ends.  If there are no buffered
        thinking chunks (e.g. the model didn't use extended thinking) this
        is a no-op.
        """
        self.flush_thinking()
        # Mark the last in-progress task as complete now that the stream is done.
        if self._in_progress_task_id:
            for t in self._tasks:
                if t.get("task_id") == self._in_progress_task_id:
                    t["status"] = "complete"
            self._in_progress_task_id = None

    def has_tasks(self) -> bool:
        """Return True if at least one task has been created."""
        return bool(self._tasks)

    def build_blocks(self) -> list[dict[str, Any]]:
        """Return the task list suitable for ``send_plan_block(plan_tasks=…)``.

        Returns an empty list when no content was accumulated so that
        ``send_plan_block`` exits early without posting anything.
        """
        return list(self._tasks)

    def flush_thinking(self) -> None:
        """Append the buffered thinking chunks to the plan as a "Thinking" step.

        Each burst of reasoning becomes its own step, in the position where it
        happened, so the plan reads as an ordered trail of thinking and actions
        and a later burst never replaces an earlier one.  A no-op when nothing
        is buffered.
        """
        if not self._thinking_buffer:
            return

        details_text = "\n".join(self._thinking_buffer)[: self.MAX_DETAILS_CHARS]
        self._thinking_buffer.clear()

        self._task_counter += 1
        self._evict_if_full()
        self._tasks.append(
            {
                "task_id": f"task_thinking_{self._task_counter}",
                "title": "Thinking",
                "status": "complete",
                "details": _rich_text(details_text),
            }
        )

    # ── internals ─────────────────────────────────────────────────────────────

    def _evict_if_full(self) -> None:
        """Drop the oldest finished step so the plan stays within Slack's limit."""
        if len(self._tasks) < self.MAX_TASKS:
            return
        for i, task in enumerate(self._tasks):
            if task.get("task_id") != self._in_progress_task_id:
                self._tasks.pop(i)
                return
