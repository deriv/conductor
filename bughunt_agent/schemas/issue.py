"""Pydantic schema for a single bug/issue extracted from a bughunt channel dump."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, model_validator


class IssueSource(BaseModel):
    """Points back to the dump message that first raised the issue.

    ``timestamp`` + ``sender`` let a human find the message; ``channel_id`` +
    ``message_ts`` (+ ``thread_ts`` for a reply) are the raw Slack pointers that
    let a tool jump straight to it (e.g. build a permalink or call the Slack API).
    """

    timestamp: str
    """ISO-8601 timestamp copied verbatim from the dump line, e.g. "2026-01-15T10:30:00Z"."""

    sender: str
    """Sender identity copied verbatim from the dump line, e.g. "@jane (<@U08TQ...>, jane@x.com)"."""

    permalink: str = ""
    """One-click https Slack link to the exact message, copied verbatim from the
    line's ``[link:<url>]`` tag. This is the clickable "evidence" — safe to embed
    in GitHub issues / Slack (not PII). Empty when the dump had no link tag."""

    deep_link: str = ""
    """Native ``slack://`` app deep link to the exact message, copied verbatim from
    the line's ``[applink:<url>]`` tag. Opens straight in the Slack app; best for
    the Slack pickup list (GitHub renders custom schemes as inert text). Not PII.
    Empty when the dump had no applink tag."""

    channel_id: str = ""
    """Slack channel id the message was posted in, copied from the dump's
    ``Channel: #<name> (<channel_id>)`` header line, e.g. "C0000000050"."""

    message_ts: str = ""
    """Raw Slack ts / message id, copied from the line's ``[msg:<ts>]`` tag,
    e.g. "1783405993.456700". Doubles as the message id for Slack API calls."""

    thread_ts: str | None = None
    """Root ts of the thread the message belongs to, copied from the line's
    ``[thread:<ts>]`` tag. Null when the message is not part of a thread."""


class Issue(BaseModel):
    """A single bug/issue extracted from a bughunt Slack channel dump."""

    bug_name: str
    """Short imperative title, e.g. "Chat crashes on image upload"."""

    bug_domain: Literal["mobile", "web", "secondary", "unknown"]

    product: str = "unknown"
    """The product surface/site the bug was found on, e.g. "your-app.com",
    "blog.your-app.com", "staging.your-app.com", or "Native Mobile App".
    Free-text since new surfaces appear over time; "unknown" when the dump gives no clue which surface is affected."""

    category: str
    """Free-text category, e.g. "uiux", "functional", "performance"."""

    description: str
    """Expected vs. actual behavior; repro steps if the thread has them."""

    assigned_to: str | None = None
    """Set ONLY if explicitly handed off in the thread (e.g. "@dave take this")."""

    assignee_slack_id: str | None = None
    """Slack user id (e.g. "U08TQ...") of the owner — whoever ``assigned_to`` or, when
    there is no explicit handoff, ``suggested_assignee`` refers to — copied from that
    person's ``<@UID>`` mention token in the dump so a Slack pickup list can @-tag them.
    Set whenever the owner was @-mentioned (explicit OR suggested); null only when the
    owner was never mentioned so no id exists."""

    suggested_assignee: str | None = None
    """Model's inference when there is no explicit handoff."""

    suggestion_reasoning: str | None = None
    """One line explaining why suggested_assignee was picked; required iff suggested_assignee is set."""

    status: Literal["to_do", "in_progress", "released", "done", "blocked", "wont_fix"]

    confidence: Literal["high", "medium", "low"]
    """How sure this is a real bug vs. casual griping."""

    source: IssueSource

    labels: str
    """The bughunt channel name, e.g. "qa_bughunt_2"."""

    priority: Literal["P0", "P1", "P2", "P3"]


# Keys LiteLLM / Claude tool-calling sometimes wrap the real payload under.
_TOOL_ENVELOPE_KEYS = ("params", "parameters", "query", "input", "arguments", "args")


def _maybe_json_loads(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "[{":
        return value
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return value


def unwrap_issue_list_payload(data: Any) -> Any:
    r"""Normalize LiteLLM/ADK tool-call envelopes into ``{"issues": [...]}``.

    Observed wrappers from adk-web logs after switching to ``IssueList``:
    - ``{"params": {"issues": [...]}}`` / ``parameters`` / ``query``
    - ``{"$FUNCTION_NAME": "...", "params": {"issues": [...]}}``
    - ``{"issues": "{\\"issues\\": [...]}"}`` (double-encoded JSON string)
    - a bare JSON string of either of the above
    """
    data = _maybe_json_loads(data)
    if isinstance(data, list):
        return {"issues": data}
    if not isinstance(data, dict):
        return data

    # Correct shape, but issues may itself be a JSON string / nested object.
    if "issues" in data:
        issues = _maybe_json_loads(data["issues"])
        if isinstance(issues, dict) and "issues" in issues:
            return unwrap_issue_list_payload(issues)
        if isinstance(issues, list):
            return {**data, "issues": issues}
        return data

    for key in _TOOL_ENVELOPE_KEYS:
        if key not in data:
            continue
        inner = unwrap_issue_list_payload(data[key])
        if isinstance(inner, dict) and "issues" in inner:
            return inner

    # Tool-call style: {"$FUNCTION_NAME": "…", "params"|"arguments": {...}}
    for key, val in data.items():
        if key.startswith("$"):
            continue
        if key in _TOOL_ENVELOPE_KEYS or isinstance(val, dict | str | list):
            inner = unwrap_issue_list_payload(val)
            if isinstance(inner, dict) and "issues" in inner:
                return inner

    return data


class IssueList(BaseModel):
    """Wrapper required by LiteLLM structured outputs (bare ``list[Issue]`` is a
    ``types.GenericAlias`` and is rejected). Also unwraps tool-call envelopes
    LiteLLM sometimes nests the real payload under.
    """

    issues: list[Issue]

    @model_validator(mode="before")
    @classmethod
    def _unwrap_envelopes(cls, data: Any) -> Any:
        return unwrap_issue_list_payload(data)
