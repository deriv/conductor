"""Plan-post and approval gate for interactive issue-to-PR Slack sessions."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Awaitable, Callable
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.callbacks.write_confirmation import (
    APPROVAL_PHRASES,
    MENTION_RE,
    text_from_content,
)
from src.logging import get_logger
from src.utils.issue_to_pr_ci_mode import is_ci_mode
from src.utils.session_workspace import bind_session_workspace_if_unbound

logger = get_logger(__name__)

PLAN_POSTED_KEY = "issue_to_pr_plan_posted"
PLAN_APPROVED_KEY = "issue_to_pr_plan_approved"

# Tool calls always allowed regardless of approval state (none today — OpenSpec
# planning artifacts are written via the generic filesystem tools below, gated
# instead by the openspec/changes/ path check).
PLANNING_TOOLS: frozenset[str] = frozenset()

# Mutating tools blocked until the user approves the posted plan.
# Fork/clone/inspect tools are intentionally excluded so the agent can inspect
# the repository before presenting the plan.
IMPLEMENTATION_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "create_branch",
        "push_files",
        "apply_patch",
        "create_pull_request",
        "update_pull_request_description",
        "write_file",
        "edit_file",
        "delete_file",
        "move_file",
        "create_directory",
        "run_command",
    }
)

# Filesystem write tools -> the argument name(s) that carry a target path.
# Used to allow drafting/updating OpenSpec planning artifacts (proposal.md,
# design.md, tasks.md under openspec/changes/<name>/) *before* plan approval,
# while still blocking writes to actual application code until approved.
_PATH_ARG_NAMES: dict[str, tuple[str, ...]] = {
    "write_file": ("file_path",),
    "edit_file": ("file_path",),
    "create_directory": ("directory_path",),
    "move_file": ("source_path", "destination_path"),
    "delete_file": ("file_path",),
}

# Matches openspec/changes/<name>/... — a specific change's own planning dir,
# not the openspec/changes/ root itself or the shared openspec/specs/ tree.
_OPENSPEC_CHANGE_DIR_RE = re.compile(r"/openspec/changes/[^/]+/")


def _is_openspec_change_path(path: str) -> bool:
    """Return True when *path* targets an OpenSpec change's own planning dir.

    ``path`` may be absolute (e.g. the cloned repo root under a session
    workspace: ``/tmp/.../repo/openspec/changes/<name>/proposal.md``), so this
    matches ``openspec/changes/<name>/`` anywhere in the path rather than only
    at its start. ``openspec/specs/`` — the shared, already-accepted spec
    tree — is deliberately *not* exempted: it isn't the plan being drafted,
    so pre-approval writes there must still go through the approval gate.

    Collapses ``..``/``.`` segments first — a payload like
    ``openspec/changes/x/../../../etc/passwd`` contains the literal substring
    ``openspec/changes/`` but actually escapes that tree once resolved, and
    must not be treated as an allowed pre-approval planning write.
    """
    normalized = posixpath.normpath(str(path).strip().replace("\\", "/"))
    normalized = f"/{normalized.strip('/')}/"
    return _OPENSPEC_CHANGE_DIR_RE.search(normalized) is not None


def _targets_only_openspec_paths(tool_name: str, args: dict[str, Any]) -> bool:
    """Return True when every path argument of a write tool stays under openspec/."""
    arg_names = _PATH_ARG_NAMES.get(tool_name)
    if not arg_names:
        return False
    paths = [args[name] for name in arg_names if args.get(name)]
    return bool(paths) and all(_is_openspec_change_path(path) for path in paths)


_APPROVAL_PHRASES: tuple[str, ...] = APPROVAL_PHRASES
_MENTION_RE = MENTION_RE
_APPROVAL_WORD_RE = re.compile(
    r"\b(" + "|".join(re.escape(p) for p in _APPROVAL_PHRASES) + r")\b"
)


_text_from_content = text_from_content


def _extract_user_text(callback_context: CallbackContext) -> str:
    return _text_from_content(callback_context.user_content)


def _recent_user_texts(
    callback_context: CallbackContext, *, limit: int = 4
) -> list[str]:
    """Collect recent user-authored text from the session (newest first).

    Sub-agents invoked via the orchestrator often receive a relay/delegation
    message in ``user_content`` instead of the raw Slack reply (e.g. "yes").
    Scanning session events recovers the actual user confirmation.
    """
    texts: list[str] = []
    seen: set[str] = set()

    def _add(text: str) -> None:
        normalized = text.strip()
        if normalized and normalized not in seen:
            seen.add(normalized)
            texts.append(normalized)

    _add(_extract_user_text(callback_context))

    session = callback_context.session
    for event in reversed(getattr(session, "events", []) or []):
        if getattr(event, "author", None) != "user":
            continue
        _add(_text_from_content(getattr(event, "content", None)))
        if len(texts) >= limit:
            break

    return texts


def is_approval_message(text: str) -> bool:
    """Return True when *text* is an explicit plan-approval signal."""
    normalized = _MENTION_RE.sub("", text.strip().lower())
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if not normalized:
        return False
    if normalized in _APPROVAL_PHRASES:
        return True
    if any(
        normalized == phrase
        or normalized.startswith(f"{phrase} ")
        or normalized.startswith(f"{phrase},")
        or normalized.startswith(f"{phrase}.")
        for phrase in _APPROVAL_PHRASES
    ):
        return True
    # Orchestrator relay messages often embed the user's confirmation, e.g.
    # "The user confirmed yes — proceed with the implementation."
    return _APPROVAL_WORD_RE.search(normalized) is not None


def _mark_plan_approved(state: Any, *, plan_already_posted: bool) -> None:
    state[PLAN_APPROVED_KEY] = True
    if not state.get(PLAN_POSTED_KEY):
        state[PLAN_POSTED_KEY] = True
        logger.info(
            "issue_to_pr_plan_approved_by_user",
            plan_already_posted=plan_already_posted,
            chat_only_plan=True,
        )
    else:
        logger.info(
            "issue_to_pr_plan_approved_by_user",
            plan_already_posted=plan_already_posted,
            chat_only_plan=False,
        )


def detect_plan_approval_from_user_message(callback_context: CallbackContext) -> None:
    """Mark the plan approved when a recent user message is an approval signal."""
    if is_ci_mode():
        return

    state = callback_context.state
    if state.get(PLAN_APPROVED_KEY):
        return

    for user_text in _recent_user_texts(callback_context):
        if is_approval_message(user_text):
            _mark_plan_approved(
                state,
                plan_already_posted=bool(state.get(PLAN_POSTED_KEY)),
            )
            return


def check_plan_approval_gate(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
) -> dict[str, Any] | None:
    """Return an error dict when a write tool must wait on plan approval."""
    if is_ci_mode():
        return None

    tool_name = tool.name
    if tool_name in PLANNING_TOOLS:
        return None
    if tool_name not in IMPLEMENTATION_WRITE_TOOLS:
        return None

    # OpenSpec proposal drafting (proposal.md / design.md / tasks.md under
    # openspec/changes/<name>/) is always allowed — it is the plan itself, not
    # an implementation change, and must be writable before approval exists.
    if _targets_only_openspec_paths(tool_name, args):
        return None

    # Re-check approval immediately before each write tool. Sub-agents may not
    # run before_agent_callback with the raw Slack confirmation text.
    detect_plan_approval_from_user_message(tool_context)

    state = tool_context.state
    if state.get(PLAN_APPROVED_KEY):
        return None

    if not state.get(PLAN_POSTED_KEY):
        return {
            "error": "PLAN_REQUIRED",
            "tool_name": tool_name,
            "message": (
                "Present your implementation plan to the user first, then end your turn "
                "and wait for them to reply Yes / Approved / Go ahead. Use OpenSpec to "
                "plan: openspec_create_change, then write proposal.md / tasks.md under "
                "openspec/changes/<name>/ (allowed pre-approval) before asking for "
                "approval. Do not mention internal gates or session state to the user."
            ),
        }

    return {
        "error": "PLAN_NOT_APPROVED",
        "tool_name": tool_name,
        "message": (
            "The user has not approved the plan yet. End your turn and wait for them "
            "to reply Yes / Approved / Go ahead, or revise the plan if they gave "
            "feedback. Do not mention internal gates or session state to the user."
        ),
    }


def make_chained_before_tool_callback(
    base_handler: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    """Run the plan-approval gate before the standard before-tool handler."""

    async def chained(
        tool: BaseTool,
        args: dict,
        tool_context: ToolContext,
    ) -> Any:
        bind_session_workspace_if_unbound(tool_context.session.id)
        blocked = check_plan_approval_gate(tool, args, tool_context)
        if blocked is not None:
            logger.info(
                "issue_to_pr_plan_gate_blocked",
                tool_name=tool.name,
                error=blocked.get("error"),
            )
            return blocked
        return await base_handler(tool, args, tool_context)

    return chained
