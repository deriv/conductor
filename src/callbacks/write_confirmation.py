"""Code-enforced human confirmation before an agent writes outside the thread.

Several agents draft something in Slack (a PR review, a workflow trigger) and
must not act on it until a person says so. A prompt instruction alone can be
skipped by the model, so this module provides a ``before_tool_callback`` gate
that refuses the write tool in code.

A gated tool call is allowed only when **all** of these hold:

1. The newest user message in the session is an explicit confirmation
   (``yes``, ``approved``, ``go ahead`` …) with no negation or caveat.
2. The agent showed something (a text reply) *after* the previous user
   message and *before* that confirmation — i.e. the person confirmed a
   draft, not their own original request.

Unattended runs skip the gate only through a server-side signal passed in
as ``bypass`` (an env var set by the CI runner, a build flag, the cron
runner's session-state flag, or a configured sender allowlist). Text inside
a request can never open the gate.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.logging import get_logger

logger = get_logger(__name__)

CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"

# Session-state flag the cron runner (and the CI browser-job poller) seed on
# every unattended session. Mirrors ``src.cron.runner.UNATTENDED_STATE_KEY``;
# duplicated as a literal so this module stays import-light.
CRON_UNATTENDED_STATE_KEY = "_cron_unattended"

# Shared with issue_to_pr_agent's plan-approval gate.
APPROVAL_PHRASES: tuple[str, ...] = (
    "yes",
    "approved",
    "approve",
    "go ahead",
    "implement it",
    "lgtm",
    "looks good",
    "proceed",
    "confirm",
    "confirmed",
)

# Extra short replies accepted as confirming a write (not a plan).
_WRITE_CONFIRMATION_PHRASES: tuple[str, ...] = (
    *APPROVAL_PHRASES,
    "y",
    "yep",
    "yeah",
    "ok",
    "okay",
    "sure",
    "do it",
    "post it",
    "ship it",
    "run it",
    "trigger it",
)

MENTION_RE = re.compile(r"<@[^>]+>")

# Server-added author header (slack_app ``_tag_message_author``): always the
# first line of a Slack turn, never user-controlled.
_SLACK_AUTHOR_HEADER_RE = re.compile(r"\A\[Slack message from [^\]\n]*\][^\n]*\n")

_NEGATION_RE = re.compile(
    r"\b(no|nope|not|don'?t|do not|never|wait|hold|stop|cancel|later|"
    r"instead|but|except|change|edit|revise|before)\b"
)

_CONFIRMATION_START_RE = re.compile(
    r"\A(?:"
    + "|".join(
        re.escape(p) for p in sorted(_WRITE_CONFIRMATION_PHRASES, key=len, reverse=True)
    )
    + r")(?![\w'])"
)

# A confirmation is a short reply. Longer messages carry new instructions and
# should be read back to the user before anything is written.
_MAX_CONFIRMATION_WORDS = 12


def text_from_content(content: Any) -> str:
    """Join the text parts of an ADK ``Content`` (empty string when none)."""
    if content is None:
        return ""
    parts = getattr(content, "parts", None) or []
    texts: list[str] = []
    for part in parts:
        text = getattr(part, "text", None)
        if text:
            texts.append(text)
    return "\n".join(texts).strip()


def _strip_slack_author_header(text: str) -> str:
    return _SLACK_AUTHOR_HEADER_RE.sub("", text.lstrip(), count=1)


def is_explicit_confirmation(text: str) -> bool:
    """Return True when *text* is a short, unqualified "yes, do it" reply.

    Stricter than the plan-approval matcher: the message must *start* with a
    confirmation phrase, stay short, and contain no negation or caveat
    ("yes but change the title" is not a confirmation).
    """
    body = _strip_slack_author_header(text or "")
    normalized = MENTION_RE.sub("", body.lower())
    normalized = re.sub(r"\s+", " ", normalized).strip()
    normalized = normalized.strip(" .!,:;-—👍✅")
    if not normalized:
        return False
    if len(normalized.split()) > _MAX_CONFIRMATION_WORDS:
        return False
    if "?" in normalized:
        return False
    if _NEGATION_RE.search(normalized):
        return False
    return _CONFIRMATION_START_RE.match(normalized) is not None


def _is_user_text_event(event: Any) -> bool:
    return getattr(event, "author", None) == "user" and bool(
        text_from_content(getattr(event, "content", None))
    )


def _is_agent_text_event(event: Any) -> bool:
    author = getattr(event, "author", None)
    if not author or author == "user":
        return False
    return bool(text_from_content(getattr(event, "content", None)))


def confirmed_after_draft(events: Iterable[Any]) -> bool:
    """True when the newest user message confirms a reply the agent already showed.

    Walks the session backwards: the newest user text event must be an
    explicit confirmation, and an agent text event must sit between it and
    the user message before it.
    """
    history = list(events)
    latest_user_idx: int | None = None
    for idx in range(len(history) - 1, -1, -1):
        if _is_user_text_event(history[idx]):
            latest_user_idx = idx
            break
    if latest_user_idx is None:
        return False

    latest_text = text_from_content(history[latest_user_idx].content)
    if not is_explicit_confirmation(latest_text):
        return False

    for idx in range(latest_user_idx - 1, -1, -1):
        event = history[idx]
        if _is_user_text_event(event):
            return False
        if _is_agent_text_event(event):
            return True
    return False


def is_cron_unattended(tool_context: ToolContext) -> bool:
    """True when the cron runner seeded this session as unattended."""
    try:
        value = tool_context.state.get(CRON_UNATTENDED_STATE_KEY)
    except Exception:
        return False
    return str(value).strip().lower() == "true"


def make_write_confirmation_gate(
    *,
    gate_name: str,
    gated_tools: Iterable[str],
    bypass: Callable[[ToolContext], bool],
    block_message: str,
) -> Callable[[BaseTool, dict[str, Any], ToolContext], dict[str, Any] | None]:
    """Build a sync gate that returns an error dict when a write must wait.

    Args:
        gate_name: Short name used in logs.
        gated_tools: Tool names that need a person's confirmation.
        bypass: Server-side predicate; True means the run is unattended and
            pre-authorized (never derived from message text).
        block_message: Instruction returned to the model when blocked.

    """
    gated = frozenset(gated_tools)

    def check(
        tool: BaseTool,
        args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        tool_name = tool.name
        if tool_name not in gated:
            return None
        if bypass(tool_context):
            logger.info(
                "write_confirmation_bypassed", gate=gate_name, tool_name=tool_name
            )
            return None

        session = getattr(tool_context, "session", None)
        events = getattr(session, "events", None) or []
        if confirmed_after_draft(events):
            logger.info(
                "write_confirmation_granted", gate=gate_name, tool_name=tool_name
            )
            return None

        logger.info("write_confirmation_blocked", gate=gate_name, tool_name=tool_name)
        return {
            "error": CONFIRMATION_REQUIRED,
            "tool_name": tool_name,
            "message": block_message,
        }

    return check


def chain_write_confirmation_gate(
    gate: Callable[[BaseTool, dict[str, Any], ToolContext], dict[str, Any] | None],
    base_handler: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """Run *gate* before an agent's standard async before-tool handler."""

    async def chained(
        tool: BaseTool,
        args: dict,
        tool_context: ToolContext,
    ) -> Any:
        blocked = gate(tool, args, tool_context)
        if blocked is not None:
            return blocked
        return await base_handler(tool, args, tool_context)

    return chained


# ---------------------------------------------------------------------------
# PR review posting (code_reviewer, security_reviewer)
# ---------------------------------------------------------------------------

REVIEW_WRITE_TOOLS: frozenset[str] = frozenset(
    {"review_pull_request", "add_pull_request_comment"}
)

_REVIEW_BLOCK_MESSAGE = (
    "Nothing was posted. Show the user the complete review (or comment) in this "
    "thread, ask whether to post it to the pull request, then end your turn and "
    "wait for them to reply yes. Call the tool again only after that reply. If "
    "they ask for changes, revise the draft and ask again. Do not mention "
    "internal gates or session state to the user."
)


def make_review_posting_gate(
    *,
    ci_mode: Callable[[], bool],
    unattended_ci: bool = False,
) -> Callable[[BaseTool, dict[str, Any], ToolContext], dict[str, Any] | None]:
    """Gate PR review/comment posting on a person's confirmation in Slack.

    Bypassed only for unattended runs: the agent was built for CI
    (``unattended_ci``), the reviewer's CI env flag is set (``ci_mode``), or
    the cron runner marked the session unattended.
    """

    def _bypass(tool_context: ToolContext) -> bool:
        return unattended_ci or ci_mode() or is_cron_unattended(tool_context)

    return make_write_confirmation_gate(
        gate_name="review_posting",
        gated_tools=REVIEW_WRITE_TOOLS,
        bypass=_bypass,
        block_message=_REVIEW_BLOCK_MESSAGE,
    )
