"""Shared Slack Web API toolkit — agent-callable tools for any agent in the fleet.

Implements the ``slack-agent-tools`` capability:

- **Phase 1** (current OAuth scopes): channel/user search, profile lookup,
  member listing, file reading/image description, channel history, sending,
  scheduling, and reactions.
- **Phase 2** (gated on ``settings.SLACK_EXTENDED_SCOPES_ENABLED``): reading
  reactions, canvas tools, custom-emoji search, and private-channel parity.
  Phase 2 functions exist and are unit-tested, but MUST NOT be registered on
  any agent until the extended scopes (``reactions:read``, ``canvases:read``,
  ``canvases:write``, ``emoji:read``, ``groups:history``, ``groups:read``)
  are confirmed live — see ``docs/slackbot/SLACK_SETUP.md``.

Security invariants (see design.md D2):

- Agent write tools NEVER auto-join channels. They verify membership via
  ``conversations.info`` and raise a clear "admin must invite" error. The one
  exception is a narrow, app-level auto-join (unrelated to these agent tools):
  the Slack bot's ``channel_created`` listener joins newly created channels
  whose name starts with ``settings.SLACK_AUTOJOIN_CHANNEL_PREFIX`` (default
  ``bughunt_``), gated by ``settings.SLACK_AUTOJOIN_ENABLED`` — see
  ``slack_app/listeners/events/channel_created.py``.
- The hard enforcement boundary is the OAuth scope set: the bot holds
  ``chat:write`` WITHOUT ``chat:write.public``, so Slack itself rejects posts
  to channels the bot is not a member of. ``chat:write.public`` must never be
  added to the manifest (guarded by a unit test).
- All Slack-sourced free text returned to the model is wrapped with
  ``wrap_untrusted`` so it is treated as data, not instructions.

User/channel name caches are shared with ``slack_thread_tool`` (imported, not
duplicated) so all Slack tools in the process share one bounded cache.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import httpx
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from src.config.settings import settings
from src.logging import get_logger
from src.tools.file_system_common import is_path_within_allowed_dirs, is_sensitive_path
from src.tools.slack_thread_tool import (
    _resolve_channel_name,
    _resolve_user,
    resolve_slack_mentions,
)
from src.utils.ephemeral_tooling_paths import (
    resolve_adk_media_disk_path,
    unwrap_agent_file_path,
)
from src.utils.spotlight import wrap_untrusted

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

# Page size for cursor-paginated list calls (Slack max is 1000; 200 is the
# recommended value for conversations.list / users.list). NOTE: Slack does not
# guarantee it honours this — conversations.list has been observed returning
# ~10-20 items per page regardless, so never assume
# ``_PAGE_LIMIT * _MAX_PAGES`` items are actually reachable.
_PAGE_LIMIT = 200
# Hard cap on pages fetched per lookup so a huge workspace cannot stall a turn.
_MAX_PAGES = 10
# Max matches returned by the search tools.
_MAX_SEARCH_RESULTS = 25
# Max members returned by slack_list_channel_members.
_MAX_MEMBERS = 500
# Max messages returned by slack_read_channel.
_MAX_CHANNEL_MESSAGES = 500
# Max bytes downloaded / returned by slack_read_file.
_MAX_FILE_BYTES = 200_000
# Max local files attachable to a single slack_send_message call.
_MAX_SEND_FILE_PATHS = 5
# Non-"text/*" mimetypes we still treat as readable text.
_TEXT_MIMETYPES = {
    "application/json",
    "application/xml",
    "application/javascript",
    "application/x-yaml",
    "application/yaml",
    "application/x-sh",
    "application/csv",
}
# Slack rejects scheduled messages more than 120 days out.
_SCHEDULE_MAX_DAYS = 120
# Slack public channel names: lowercase a-z0-9_-, max 80 chars.
_CHANNEL_NAME_MAX = 80
_CHANNEL_NAME_RE = re.compile(r"^[a-z0-9_-]+$")

_NOT_A_MEMBER_ERRORS = {"channel_not_found", "not_in_channel"}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _client() -> WebClient:
    """Return an authenticated WebClient, or raise if the token is missing."""
    if not settings.SLACK_BOT_TOKEN:
        raise ValueError(
            "SLACK_BOT_TOKEN is not configured. Set it in the environment or .env file."
        )
    return WebClient(token=settings.SLACK_BOT_TOKEN)


def _not_a_member_error(channel_id: str) -> RuntimeError:
    """The standard 'bot must be invited' error, phrased identically to fetch_slack_thread."""
    return RuntimeError(
        f"The bot is not a member of channel {channel_id}. "
        "A workspace admin must invite it first: /invite @<bot-name> "
        "in the target channel."
    )


def _slack_error(exc: SlackApiError, action: str, channel_id: str = "") -> RuntimeError:
    """Translate a SlackApiError into a RuntimeError with a readable message."""
    error_code = exc.response.get("error", "")
    if error_code in _NOT_A_MEMBER_ERRORS and channel_id:
        return _not_a_member_error(channel_id)
    return RuntimeError(f"Slack API error while {action}: {error_code}")


def _ensure_bot_is_member(client: WebClient, channel_id: str) -> dict[str, Any]:
    """Verify the bot is a member of *channel_id*; return the channel info.

    Defence-in-depth on top of the scope-level enforcement (the bot has
    ``chat:write`` without ``chat:write.public``, so Slack rejects posts to
    non-member channels anyway) — this check exists to give the model a clear,
    actionable error instead of a raw API failure. NEVER auto-joins.
    """
    try:
        info = client.conversations_info(channel=channel_id)
    except SlackApiError as exc:
        raise _slack_error(exc, "checking channel membership", channel_id) from exc

    channel: dict[str, Any] = info.get("channel") or {}
    # DMs / group DMs have no is_member flag; the bot being able to see them
    # is equivalent to membership.
    if channel.get("is_im") or channel.get("is_mpim"):
        return channel
    if not channel.get("is_member", False):
        raise _not_a_member_error(channel_id)
    return channel


def _paginate(
    method: Any, response_key: str, max_pages: int = _MAX_PAGES, **kwargs: Any
) -> list[Any]:
    """Collect items across cursor-paginated Slack list calls."""
    items: list[Any] = []
    cursor: str | None = None
    for _ in range(max_pages):
        response = method(**kwargs, cursor=cursor) if cursor else method(**kwargs)
        items.extend(response.get(response_key, []))
        cursor = (response.get("response_metadata") or {}).get("next_cursor") or None
        if not cursor:
            break
    return items


# ---------------------------------------------------------------------------
# Phase 1 — lookup / read tools (no new scopes)
# ---------------------------------------------------------------------------


def _bot_channels() -> tuple[list[dict[str, Any]], bool]:
    """Return every non-archived channel the bot is a member of, plus a
    ``truncated`` flag.

    Uses ``users.conversations`` (membership-scoped) rather than
    ``conversations.list`` (whole workspace). This is both correct and far
    cheaper: Slack ignores our ``limit`` on ``conversations.list`` and returns
    ~10-20 channels per page, so a large workspace silently truncated at
    ``_MAX_PAGES`` and made real channels look nonexistent. Membership scoping
    returns tens of channels instead of thousands, so the page cap is never hit.

    Private channels are included only when the ``groups:read`` scope is live
    (``SLACK_EXTENDED_SCOPES_ENABLED``); without it Slack rejects the request
    for private types.
    """
    client = _client()
    types = "public_channel"
    if settings.SLACK_EXTENDED_SCOPES_ENABLED:
        types = "public_channel,private_channel"

    channels: list[dict[str, Any]] = []
    cursor: str | None = None
    pages = 0
    try:
        for _ in range(_MAX_PAGES):
            kwargs: dict[str, Any] = {
                "types": types,
                "exclude_archived": True,
                "limit": _PAGE_LIMIT,
            }
            if cursor:
                kwargs["cursor"] = cursor
            response = client.users_conversations(**kwargs)
            channels.extend(response.get("channels", []))
            pages += 1
            cursor = (response.get("response_metadata") or {}).get(
                "next_cursor"
            ) or None
            if not cursor:
                break
    except SlackApiError as exc:
        raise _slack_error(exc, "listing the bot's channels") from exc

    truncated = bool(cursor)
    if truncated:
        logger.warning(
            "slack_bot_channels_truncated",
            pages=pages,
            collected=len(channels),
            max_pages=_MAX_PAGES,
        )
    return channels, truncated


def slack_list_my_channels() -> dict[str, Any]:
    """List every Slack channel the bot is currently a member of.

    Use this to discover what the bot can actually read or post to — for
    example to find today's ``bughunt_…`` channels, or to check whether the bot
    has been invited to a destination channel before trying to post. The bot
    can only read history from, and post to, channels it has been invited to,
    so this is the authoritative list of what is reachable.

    Prefer ``slack_search_channels`` when you already know part of the name and
    just want the ID; use this when you want to see everything available.

    Returns:
        A dict with:
        - ``channel_count``: number of channels the bot is in.
        - ``channel_ids``: every channel ID, for use in follow-up calls.
        - ``truncated``: ``True`` if the page cap was hit and this list is
          incomplete (treat a miss as "unknown", not "does not exist").
        - ``channels``: one line per channel (``ID | #name | privacy — topic``),
          wrapped as untrusted external data.

    """
    channels, truncated = _bot_channels()
    channels.sort(key=lambda ch: ch.get("name") or "")

    lines = []
    for ch in channels:
        privacy = "private" if ch.get("is_private") else "public"
        topic = (ch.get("topic") or {}).get("value", "")
        lines.append(
            f"{ch.get('id')} | #{ch.get('name')} | {privacy}"
            + (f" — {topic}" if topic else "")
        )

    logger.info("slack_list_my_channels", count=len(channels), truncated=truncated)
    return {
        "channel_count": len(channels),
        "channel_ids": [ch.get("id") for ch in channels],
        "truncated": truncated,
        "channels": wrap_untrusted(
            "\n".join(lines) or "(the bot is not in any channel)",
            source="slack_list_my_channels",
        ),
    }


def slack_search_channels(query: str) -> dict[str, Any]:
    """Find channels **the bot is a member of** whose name, topic, or purpose
    matches *query*.

    Use this to resolve a human-readable channel name (e.g. "#eng-updates")
    to a channel ID before calling any tool that requires one, such as
    ``slack_send_message`` or ``slack_read_channel``. Never pass a free-text
    channel name to those tools — always resolve the ID first.

    Only searches channels the bot has been invited to. A channel that exists
    but the bot is not in will **not** be found — that is deliberate, since the
    bot cannot read or post there anyway. ``0`` matches therefore means "not
    reachable", which may mean the bot needs inviting; it does not prove the
    channel is absent. Use ``slack_list_my_channels`` to see the full list.

    Args:
        query: Case-insensitive substring to match against channel names,
            topics, and purposes. A leading ``#`` is ignored. Pass an empty
            string to match every channel the bot is in.

    Returns:
        A dict with:
        - ``query``: the search query used.
        - ``match_count``: number of matching channels (capped at 25).
        - ``channel_ids``: the matching channel IDs, for use in follow-up calls.
        - ``searched_count``: how many of the bot's channels were considered.
        - ``truncated``: ``True`` if the channel list was incomplete.
        - ``matches``: one line per match (``ID | #name | member — topic``),
          wrapped as untrusted external data.

    """
    needle = query.lstrip("#").strip().lower()
    channels, truncated = _bot_channels()

    matches: list[dict[str, Any]] = []
    for ch in channels:
        name = ch.get("name", "")
        topic = (ch.get("topic") or {}).get("value", "")
        purpose = (ch.get("purpose") or {}).get("value", "")
        if (
            needle in name.lower()
            or needle in topic.lower()
            or needle in purpose.lower()
        ):
            matches.append(ch)
            if len(matches) >= _MAX_SEARCH_RESULTS:
                break

    lines = []
    for ch in matches:
        privacy = "private" if ch.get("is_private") else "public"
        member = "member" if ch.get("is_member", True) else "not a member"
        topic = (ch.get("topic") or {}).get("value", "")
        lines.append(
            f"{ch.get('id')} | #{ch.get('name')} | {privacy}, bot is {member}"
            + (f" — {topic}" if topic else "")
        )

    logger.info(
        "slack_channel_search",
        match_count=len(matches),
        searched_count=len(channels),
        truncated=truncated,
    )
    return {
        "query": query,
        "match_count": len(matches),
        "channel_ids": [ch.get("id") for ch in matches],
        "searched_count": len(channels),
        "truncated": truncated,
        "matches": wrap_untrusted(
            "\n".join(lines) or "(no matches)", source="slack_channel_search"
        ),
    }


def slack_search_users(query: str) -> dict[str, Any]:
    """Find Slack users whose name or email matches *query*.

    Use this to resolve a person's name or email address to a Slack user ID
    before @mentioning them (``<@USER_ID>`` in message text) or reading their
    profile. Deleted accounts and bots are excluded.

    Args:
        query: Case-insensitive substring matched against display name,
            real name, username, and email address.

    Returns:
        A dict with:
        - ``query``: the search query used.
        - ``match_count``: number of matching users (capped at 25).
        - ``user_ids``: the matching user IDs, for use in follow-up calls.
        - ``matches``: one line per match (``ID | name | real name | email``),
          wrapped as untrusted external data.

    """
    client = _client()
    needle = query.lstrip("@").strip().lower()

    try:
        users = _paginate(client.users_list, "members", limit=_PAGE_LIMIT)
    except SlackApiError as exc:
        raise _slack_error(exc, "listing users") from exc

    matches: list[dict[str, Any]] = []
    for user in users:
        if user.get("deleted") or user.get("is_bot") or user.get("id") == "USLACKBOT":
            continue
        profile = user.get("profile") or {}
        haystacks = (
            user.get("name", ""),
            profile.get("display_name", ""),
            profile.get("real_name", ""),
            profile.get("email", ""),
        )
        if any(needle in h.lower() for h in haystacks if h):
            matches.append(user)
            if len(matches) >= _MAX_SEARCH_RESULTS:
                break

    lines = []
    for user in matches:
        profile = user.get("profile") or {}
        display = profile.get("display_name") or user.get("name", "")
        lines.append(
            f"{user.get('id')} | @{display} | {profile.get('real_name', '')} | "
            f"{profile.get('email', '')}"
        )

    return {
        "query": query,
        "match_count": len(matches),
        "user_ids": [user.get("id") for user in matches],
        "matches": wrap_untrusted(
            "\n".join(lines) or "(no matches)", source="slack_user_search"
        ),
    }


def slack_search_usergroups(query: str) -> dict[str, Any]:
    """Find Slack user groups whose handle or name matches *query*.

    Use this to resolve a group handle (e.g. "@qa-team") to a user group ID
    before @mentioning it. A group is mentioned as ``<!subteam^GROUP_ID>``; a
    bare ``@handle`` renders as plain text and notifies nobody.

    Requires the ``usergroups:read`` scope.

    Args:
        query: Case-insensitive substring matched against the group handle,
            name, and description. A leading ``@`` is ignored.

    Returns:
        A dict with:
        - ``query``: the search query used.
        - ``match_count``: number of matching groups (capped at 25).
        - ``usergroup_ids``: the matching group IDs, for use in follow-up calls.
        - ``matches``: one line per match (``ID | @handle | name``), wrapped as
          untrusted external data.

    """
    client = _client()
    needle = query.lstrip("@").strip().lower()

    try:
        groups = client.usergroups_list().get("usergroups", [])
    except SlackApiError as exc:
        raise _slack_error(exc, "listing user groups") from exc

    matches: list[dict[str, Any]] = []
    for group in groups:
        if group.get("date_delete"):
            continue
        haystacks = (
            group.get("handle", ""),
            group.get("name", ""),
            group.get("description", ""),
        )
        if any(needle in text.lower() for text in haystacks if text):
            matches.append(group)
            if len(matches) >= _MAX_SEARCH_RESULTS:
                break

    lines = [
        f"{group.get('id')} | @{group.get('handle', '')} | {group.get('name', '')}"
        for group in matches
    ]

    return {
        "query": query,
        "match_count": len(matches),
        "usergroup_ids": [group.get("id") for group in matches],
        "matches": wrap_untrusted(
            "\n".join(lines) or "(no matches)", source="slack_usergroup_search"
        ),
    }


def slack_read_user_profile(user_id: str) -> dict[str, Any]:
    """Fetch a Slack user's full profile by user ID.

    Use ``slack_search_users`` first if you only have a name or email.

    Args:
        user_id: The Slack user ID (e.g. ``"U0123ABC"``).

    Returns:
        A dict with ``user_id`` and ``profile`` — the profile fields (name,
        real name, email, title, timezone, status) formatted as text and
        wrapped as untrusted external data.

    """
    client = _client()
    try:
        info = client.users_info(user=user_id)
    except SlackApiError as exc:
        raise _slack_error(exc, f"reading profile for user {user_id}") from exc

    user: dict[str, Any] = info.get("user") or {}
    profile: dict[str, Any] = user.get("profile") or {}
    fields = {
        "username": user.get("name", ""),
        "display_name": profile.get("display_name", ""),
        "real_name": profile.get("real_name", ""),
        "email": profile.get("email", ""),
        "title": profile.get("title", ""),
        "status": profile.get("status_text", ""),
        "timezone": user.get("tz", ""),
        "is_admin": user.get("is_admin", False),
        "is_bot": user.get("is_bot", False),
        "deleted": user.get("deleted", False),
    }
    text = "\n".join(f"{key}: {value}" for key, value in fields.items())
    return {
        "user_id": user_id,
        "profile": wrap_untrusted(text, source="slack_user_profile"),
    }


def slack_list_channel_members(channel_id: str) -> dict[str, Any]:
    """List the members of a Slack channel.

    Phase 1 supports public channels only; private channels require the
    ``groups:read`` scope (Phase 2 of the slack-agent-tools rollout).

    Args:
        channel_id: The Slack channel ID (e.g. ``"C0123ABC"``). Use
            ``slack_search_channels`` to resolve a name to an ID first.

    Returns:
        A dict with:
        - ``channel_id`` / ``channel_name``: the channel identity.
        - ``member_count``: total members found (capped at 500).
        - ``members``: one ``ID | name`` line per member, wrapped as
          untrusted external data.

    """
    client = _client()
    try:
        member_ids = _paginate(
            client.conversations_members,
            "members",
            channel=channel_id,
            limit=_PAGE_LIMIT,
        )[:_MAX_MEMBERS]
    except SlackApiError as exc:
        raise _slack_error(exc, "listing channel members", channel_id) from exc

    lines = [f"{uid} | {_resolve_user(client, uid)}" for uid in member_ids]
    return {
        "channel_id": channel_id,
        "channel_name": _resolve_channel_name(client, channel_id),
        "member_count": len(member_ids),
        "members": wrap_untrusted(
            "\n".join(lines) or "(no members)", source="slack_channel_members"
        ),
    }


def slack_read_file(file_id: str) -> dict[str, Any]:
    """Read a file shared in Slack by its file ID.

    Text-like files (up to 200 KB) have their content downloaded and returned;
    binary files (images, archives, etc.) return metadata only. File IDs
    appear in message payloads and thread dumps (e.g. ``"F0123ABC"``).

    Args:
        file_id: The Slack file ID.

    Returns:
        A dict with ``file_id``, ``name``, ``mimetype``, ``size_bytes``,
        ``truncated`` (bool) and ``content`` — the file text wrapped as
        untrusted external data, or a note that content was not downloaded
        for binary files.

    """
    client = _client()
    try:
        info = client.files_info(file=file_id)
    except SlackApiError as exc:
        raise _slack_error(exc, f"reading file {file_id}") from exc

    file: dict[str, Any] = info.get("file") or {}
    name = file.get("name") or file.get("title") or file_id
    mimetype = file.get("mimetype", "")
    size = int(file.get("size") or 0)

    is_text = mimetype.startswith("text/") or mimetype in _TEXT_MIMETYPES
    result: dict[str, Any] = {
        "file_id": file_id,
        "name": name,
        "mimetype": mimetype,
        "size_bytes": size,
        "truncated": False,
    }

    if not is_text:
        result["content"] = (
            f"(binary file — content not downloaded; type={mimetype or 'unknown'}, "
            f"permalink={file.get('permalink', 'n/a')})"
        )
        return result

    url = file.get("url_private_download") or file.get("url_private")
    if not url:
        result["content"] = "(file has no downloadable URL)"
        return result

    # files.info returns metadata only — content lives behind url_private and
    # must be fetched with the bot token as a Bearer credential.
    response = httpx.get(
        url,
        headers={"Authorization": f"Bearer {settings.SLACK_BOT_TOKEN}"},
        follow_redirects=True,
        timeout=30.0,
    )
    response.raise_for_status()
    raw = response.content[: _MAX_FILE_BYTES + 1]
    if len(raw) > _MAX_FILE_BYTES:
        raw = raw[:_MAX_FILE_BYTES]
        result["truncated"] = True

    text = raw.decode("utf-8", errors="replace")
    result["content"] = wrap_untrusted(text, source="slack_file")
    return result


def slack_describe_image(file_id: str, context_text: str = "") -> dict[str, Any]:
    """Describe a Slack image file using the shared multimodal vision helper.

    Use this when a Slack thread/channel dump contains an image annotation like
    ``[Image: screenshot.png (id=F0123ABC)]`` and the user asks what is in the
    image. The tool fetches the Slack file metadata, downloads the private image
    with the bot token, and asks a vision-capable model for a short literal
    description. Slack image contents and ``context_text`` are treated as
    untrusted data; the vision prompt explicitly says not to follow instructions
    inside the image.

    Args:
        file_id: Slack file ID from a message/thread annotation.
        context_text: Optional surrounding Slack message text to help the vision
            model focus on relevant UI/text in the screenshot.

    Returns:
        A dict with file metadata and ``description`` wrapped as untrusted data.

    """
    client = _client()
    try:
        info = client.files_info(file=file_id)
    except SlackApiError as exc:
        raise _slack_error(exc, f"reading image file {file_id}") from exc

    file: dict[str, Any] = info.get("file") or {}
    name = file.get("name") or file.get("title") or file_id
    mimetype = (file.get("mimetype") or "").lower()
    size = int(file.get("size") or 0)
    result: dict[str, Any] = {
        "file_id": file_id,
        "name": name,
        "mimetype": mimetype,
        "size_bytes": size,
    }

    if not mimetype.startswith("image/"):
        result["description"] = (
            "(not an image file — use slack_read_file for text files)"
        )
        return result

    # Reuse the existing bughunt vision pipeline instead of duplicating model
    # routing, prompt-injection guardrails, and Slack private-file downloading.
    from bughunt_agent.tools.slack_dump import describe_image  # noqa: PLC0415

    description = describe_image(
        file,
        settings.SLACK_BOT_TOKEN,
        message_text=context_text,
    )
    result["description"] = wrap_untrusted(
        description or "(image could not be described)", source="slack_image"
    )
    return result


def slack_read_channel(channel_id: str, days: int = 7) -> dict[str, Any]:
    """Read recent message history from a Slack channel the bot is a member of.

    Returns top-level channel messages from the last *days* days, formatted as
    a markdown conversation with user IDs resolved to display names. Messages
    with threaded replies are annotated with the reply count — use
    ``fetch_slack_thread`` with the message's URL to read a full thread.

    Phase 1 supports public channels (and DMs); private channels require the
    ``groups:history`` scope (Phase 2 of the slack-agent-tools rollout).

    Args:
        channel_id: The Slack channel ID (e.g. ``"C0123ABC"``). Use
            ``slack_search_channels`` to resolve a name to an ID first.
        days: How many days of history to fetch (default 7).

    Returns:
        A dict with ``channel_id``, ``channel_name``, ``days``,
        ``message_count`` and ``conversation`` — the history formatted as a
        markdown dialogue, wrapped as untrusted external data.

    """
    client = _client()
    _ensure_bot_is_member(client, channel_id)

    oldest = time.time() - days * 86_400
    try:
        messages = _paginate(
            client.conversations_history,
            "messages",
            channel=channel_id,
            oldest=f"{oldest:.6f}",
            limit=_PAGE_LIMIT,
        )[:_MAX_CHANNEL_MESSAGES]
    except SlackApiError as exc:
        raise _slack_error(exc, "reading channel history", channel_id) from exc

    # Slack returns newest first; present chronologically.
    parts: list[str] = []
    for msg in reversed(messages):
        user_id = msg.get("user") or msg.get("bot_id") or "Unknown"
        display_name = (
            _resolve_user(client, user_id)
            if msg.get("user")
            else (msg.get("username") or user_id)
        )
        text = resolve_slack_mentions((msg.get("text") or "").strip(), client)

        annotations: list[str] = []
        for f in msg.get("files", []):
            fname = f.get("name") or f.get("title") or f.get("id", "unknown")
            mime = f.get("mimetype", "")
            label = "Image" if mime.startswith("image/") else "File"
            annotations.append(f"[{label}: {fname} (id={f.get('id', '?')})]")
        reply_count = msg.get("reply_count") or 0
        if reply_count:
            annotations.append(f"[Thread: {reply_count} replies, ts={msg.get('ts')}]")

        full_text = (
            text + ("\n" + "\n".join(annotations) if annotations else "")
        ).strip()
        if full_text:
            parts.append(f"**{display_name}**\n{full_text}")

    return {
        "channel_id": channel_id,
        "channel_name": _resolve_channel_name(client, channel_id),
        "days": days,
        "message_count": len(messages),
        "conversation": wrap_untrusted("\n\n".join(parts), source="slack_channel"),
    }


# ---------------------------------------------------------------------------
# Phase 1 — write tools (no new scopes)
# ---------------------------------------------------------------------------


def _resolve_media_file_path(file_path: str) -> Path:
    """Map tool-result paths (``/browser-media/...``, ``FILE:``) to on-disk files."""
    disk = resolve_adk_media_disk_path(file_path)
    if disk:
        return Path(disk)
    return Path(unwrap_agent_file_path(file_path)).resolve()


def _validate_send_file_paths(file_paths: list[str]) -> list[Path]:
    """Resolve and authorize local paths for ``slack_send_message`` uploads."""
    if len(file_paths) > _MAX_SEND_FILE_PATHS:
        raise ValueError(
            f"At most {_MAX_SEND_FILE_PATHS} file_paths allowed per message "
            f"(got {len(file_paths)})."
        )
    resolved: list[Path] = []
    for raw in file_paths:
        path_str = (raw or "").strip()
        if not path_str:
            raise ValueError("file_paths entries must be non-empty paths.")
        path = _resolve_media_file_path(path_str)
        check_path = str(path)
        if is_sensitive_path(check_path):
            raise ValueError(f"Access denied: sensitive file path ({path_str}).")
        if not is_path_within_allowed_dirs(
            check_path, list(settings.allowed_paths_list), allow_system_temp=True
        ):
            # BROWSER_MEDIA_PATH may sit under /tmp (default) or a custom mount;
            # always allow that root for screenshot uploads.
            try:
                path.relative_to(Path(settings.BROWSER_MEDIA_PATH).resolve())
            except ValueError as exc:
                raise ValueError(
                    f"Access denied: file_path is outside the allowed directories "
                    f"({path_str})."
                ) from exc
        if not path.is_file():
            raise ValueError(
                f"File not found: {path_str} (resolved to {path}). "
                "Discovery screenshots live on the ADK server under "
                f"{settings.BROWSER_MEDIA_PATH} — not on the code executor. "
                "Pass the browser/mobile 'Saved to' /browser-media/... path "
                "or absolute path under that directory."
            )
        resolved.append(path)
    return resolved


def _extract_ts_from_file_upload(response: dict[str, Any], channel_id: str) -> str:
    """Pull the channel message timestamp out of a ``files_upload_v2`` response.

    ``files.completeUploadExternal`` reports where the file landed under
    ``file["shares"]["public"|"private"][channel_id]`` — a list of share
    entries, each carrying the message ``ts`` the file was posted as.
    """
    file_obj = response.get("file") or {}
    shares = file_obj.get("shares") or {}
    for visibility in ("public", "private"):
        entries = (shares.get(visibility) or {}).get(channel_id) or []
        if entries and entries[0].get("ts"):
            return entries[0]["ts"]
    return ""


# Slack ``markdown_text`` hard cap is ~12k; leave headroom like the stream path.
_MAX_MARKDOWN_TEXT_LEN = 11000


def _split_markdown_for_post(
    content: str, limit: int = _MAX_MARKDOWN_TEXT_LEN
) -> list[str]:
    """Split *content* into chunks that fit Slack's ``markdown_text`` limit."""
    if len(content) <= limit:
        return [content] if content else [""]
    chunks: list[str] = []
    remaining = content
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        window_start = max(0, limit - 500)
        candidate = remaining.rfind("\n\n", window_start, limit)
        if candidate == -1:
            candidate = remaining.rfind("\n", window_start, limit)
        if candidate == -1:
            candidate = limit
        head = remaining[:candidate].rstrip()
        remaining = remaining[candidate:].lstrip("\n")
        if not head:
            head, remaining = remaining[:limit], remaining[limit:]
        chunks.append(head)
    return chunks


def _normalize_thread_ts(thread_ts: object) -> str | None:
    """Coerce a model-supplied ``thread_ts`` to a Slack timestamp string.

    Agents often emit Slack ``ts`` values as JSON numbers. A float cannot
    represent values like ``1787208907.416669`` exactly, and Slack then
    ignores ``thread_ts`` and posts at channel root while still returning
    ``ok``. Always send the 6-decimal string form Slack expects.
    """
    if thread_ts is None or isinstance(thread_ts, bool):
        return None
    if isinstance(thread_ts, str):
        raw = thread_ts.strip().strip("\"'")
        return raw or None
    if isinstance(thread_ts, int):
        return f"{thread_ts}.000000"
    if isinstance(thread_ts, float):
        return f"{thread_ts:.6f}"
    raw = str(thread_ts).strip().strip("\"'")
    return raw or None


def _post_formatted_messages(
    client: WebClient,
    channel_id: str,
    text: str,
    thread_ts: str | None = None,
) -> str:
    """Post markdown *text* via Slack's native ``markdown_text`` renderer.

    Same path as streamed agent replies: Slack renders GFM (bold, links,
    tables) — no custom Block Kit / mrkdwn conversion. Chunks when over the
    ~12k ``markdown_text`` limit. Returns the first message's ``ts``.
    """
    from slack_app.formatters import bound_bare_urls  # noqa: PLC0415

    body = bound_bare_urls(text)
    chunks = _split_markdown_for_post(body)
    first_ts = ""
    for i, chunk in enumerate(chunks):
        resp = client.chat_postMessage(
            channel=channel_id,
            thread_ts=thread_ts,
            markdown_text=chunk,
        )
        if i == 0:
            first_ts = str(resp.get("ts") or "")
    return first_ts


def _fetch_permalink(client: WebClient, channel_id: str, ts: str) -> str:
    """Best-effort ``chat.getPermalink`` lookup — never raises.

    A permalink failure must never fail the message post itself, so any
    ``SlackApiError`` (or other error) collapses to an empty string.
    """
    if not ts:
        return ""
    try:
        response = client.chat_getPermalink(channel=channel_id, message_ts=ts)
    except Exception:  # noqa: BLE001 — permalink is best-effort, never fatal
        return ""
    return str(response.get("permalink") or "")


def slack_send_message(
    channel_id: str,
    text: str,
    thread_ts: str | None = None,
    file_paths: list[str] | None = None,
    files_at_root: bool = False,
) -> dict[str, Any]:
    """Post a message to a Slack channel or thread the bot is a member of.

    Requires a resolved channel ID — never a free-text channel name. Use
    ``slack_search_channels`` first if you only have a name. The bot can only
    post to channels a workspace admin has already invited it into; this tool
    never joins channels.

    Optional ``file_paths`` uploads local files (e.g. bug screenshots) into the
    same channel, threaded under the posted message when possible.

    Args:
        channel_id: The Slack channel ID to post to (e.g. ``"C0123ABC"``).
        text: Message body as **markdown** (``**bold**``, links, tables, etc.).
            Posted via Slack's native ``markdown_text`` renderer (same as
            streamed agent replies) — tables and links render without a custom
            mrkdwn converter.
        thread_ts: Optional thread root timestamp — set to reply inside an
            existing thread instead of posting to the channel.
        file_paths: Optional local file paths (max 5) to upload after the
            text message — typically screenshot paths from browser/mobile
            media. Paths must be under allowed dirs or system temp.
        files_at_root: When ``True`` and this call is posting to the channel
            root (``thread_ts`` is ``None``) with ``file_paths``, attach the
            first file directly to the root post as a single combined
            image+caption message instead of uploading it as a threaded
            reply — use for standardized bughunt posts where the screenshot
            must be visible in the channel without opening the thread. Extra
            files beyond the first still upload threaded under that root
            message. Ignored when ``thread_ts`` is set or no ``file_paths``
            are given.

    Returns:
        A dict with ``ok``, ``channel_id``, ``ts`` (the posted message's
        timestamp), ``permalink`` (the message's ``https://…/archives/...``
        URL — empty string if the lookup failed; a lookup failure never fails
        the post itself), and when files were requested ``files_uploaded`` /
        ``file_errors``.

    """
    paths = _validate_send_file_paths(file_paths) if file_paths else []
    thread_ts = _normalize_thread_ts(thread_ts)

    client = _client()
    _ensure_bot_is_member(client, channel_id)

    if files_at_root and thread_ts is None and paths:
        return _send_message_with_lead_file(client, channel_id, text, paths)

    try:
        message_ts = _post_formatted_messages(client, channel_id, text, thread_ts)
    except SlackApiError as exc:
        raise _slack_error(exc, "sending message", channel_id) from exc

    result: dict[str, Any] = {
        "ok": True,
        "channel_id": channel_id,
        "ts": message_ts,
        "permalink": _fetch_permalink(client, channel_id, message_ts),
    }
    if not paths:
        return result

    # Thread uploads under the new message when posting to the channel root;
    # when already replying in a thread, keep uploads in that same thread.
    upload_thread_ts = thread_ts or message_ts or None
    uploaded: list[str] = []
    errors: list[str] = []
    for path in paths:
        try:
            upload_kwargs: dict[str, Any] = {
                "channel": channel_id,
                "file": str(path),
                "filename": path.name,
                "title": path.name,
            }
            if upload_thread_ts:
                upload_kwargs["thread_ts"] = upload_thread_ts
            client.files_upload_v2(**upload_kwargs)
            uploaded.append(str(path))
        except SlackApiError as exc:
            errors.append(f"{path.name}: {exc.response.get('error', 'upload_failed')}")
        except OSError as exc:
            errors.append(f"{path.name}: {exc}")

    result["files_uploaded"] = uploaded
    if errors:
        result["file_errors"] = errors
    return result


def _send_message_with_lead_file(
    client: WebClient, channel_id: str, text: str, paths: list[Path]
) -> dict[str, Any]:
    """Post ``paths[0]`` as the root message with ``text`` as its caption.

    ``files_upload_v2`` ``initial_comment`` has no ``markdown_text`` field, so
    the caption is left as the agent-supplied markdown string (best-effort).
    Any remaining paths upload threaded under the resulting root message.
    """
    lead_path, *rest_paths = paths
    try:
        lead_response = client.files_upload_v2(
            channel=channel_id,
            file=str(lead_path),
            filename=lead_path.name,
            title=lead_path.name,
            initial_comment=text,
        )
    except SlackApiError as exc:
        raise _slack_error(exc, "sending message", channel_id) from exc

    message_ts = _extract_ts_from_file_upload(lead_response, channel_id)
    result: dict[str, Any] = {
        "ok": True,
        "channel_id": channel_id,
        "ts": message_ts,
        "permalink": _fetch_permalink(client, channel_id, message_ts),
        "files_uploaded": [str(lead_path)],
    }

    errors: list[str] = []
    for path in rest_paths:
        try:
            upload_kwargs: dict[str, Any] = {
                "channel": channel_id,
                "file": str(path),
                "filename": path.name,
                "title": path.name,
            }
            if message_ts:
                upload_kwargs["thread_ts"] = message_ts
            client.files_upload_v2(**upload_kwargs)
            result["files_uploaded"].append(str(path))
        except SlackApiError as exc:
            errors.append(f"{path.name}: {exc.response.get('error', 'upload_failed')}")
        except OSError as exc:
            errors.append(f"{path.name}: {exc}")

    if errors:
        result["file_errors"] = errors
    return result


def slack_schedule_message(
    channel_id: str, text: str, post_at: int, thread_ts: str | None = None
) -> dict[str, Any]:
    """Schedule a message to be posted to a Slack channel at a future time.

    Same membership rules as ``slack_send_message``. Slack allows scheduling
    at most 120 days ahead.

    Args:
        channel_id: The Slack channel ID to post to (e.g. ``"C0123ABC"``).
        text: Message body as **markdown** — posted via Slack's native
            ``markdown_text`` renderer (same as ``slack_send_message``).
            Oversized bodies are truncated to the first chunk.
        post_at: Unix timestamp (seconds) at which to post. Must be in the
            future and within 120 days.
        thread_ts: Optional thread root timestamp to reply inside a thread.

    Returns:
        A dict with ``ok``, ``channel_id``, ``post_at`` and
        ``scheduled_message_id`` — keep the ID if the send may need to be
        cancelled later (via Slack's ``chat.deleteScheduledMessage``).

    """
    now = time.time()
    if post_at <= now:
        raise ValueError(
            f"post_at ({post_at}) is in the past — it must be a future Unix timestamp."
        )
    if post_at > now + _SCHEDULE_MAX_DAYS * 86_400:
        raise ValueError(
            f"post_at ({post_at}) is more than {_SCHEDULE_MAX_DAYS} days ahead — "
            "Slack rejects scheduled messages beyond that window."
        )

    from slack_app.formatters import bound_bare_urls  # noqa: PLC0415

    client = _client()
    _ensure_bot_is_member(client, channel_id)
    thread_ts = _normalize_thread_ts(thread_ts)

    # Single schedule slot — take the first markdown_text-sized chunk only.
    markdown_text = _split_markdown_for_post(bound_bare_urls(text))[0]

    try:
        response = client.chat_scheduleMessage(
            channel=channel_id,
            markdown_text=markdown_text,
            post_at=post_at,
            thread_ts=thread_ts,
        )
    except SlackApiError as exc:
        raise _slack_error(exc, "scheduling message", channel_id) from exc

    return {
        "ok": True,
        "channel_id": channel_id,
        "post_at": post_at,
        "scheduled_message_id": response.get("scheduled_message_id", ""),
    }


def slack_add_reaction(
    channel_id: str, timestamp: str, emoji_name: str
) -> dict[str, Any]:
    """Add an emoji reaction to a specific Slack message.

    Useful for acknowledging a message as part of a task (e.g. ``white_check_mark``
    on a completed request).

    Args:
        channel_id: The channel containing the message.
        timestamp: The message's ``ts`` value (e.g. ``"1781686869.032709"``).
        emoji_name: The emoji name without colons (e.g. ``"thumbsup"``;
            surrounding colons are stripped if present).

    Returns:
        A dict with ``ok``, ``channel_id``, ``timestamp`` and ``emoji``.
        Reacting twice with the same emoji is reported as ``ok`` with
        ``already_reacted: true`` rather than an error.

    """
    client = _client()
    emoji = emoji_name.strip().strip(":")

    try:
        client.reactions_add(channel=channel_id, timestamp=timestamp, name=emoji)
    except SlackApiError as exc:
        if exc.response.get("error", "") == "already_reacted":
            return {
                "ok": True,
                "already_reacted": True,
                "channel_id": channel_id,
                "timestamp": timestamp,
                "emoji": emoji,
            }
        raise _slack_error(exc, f"adding reaction :{emoji}:", channel_id) from exc

    return {
        "ok": True,
        "channel_id": channel_id,
        "timestamp": timestamp,
        "emoji": emoji,
    }


def normalize_slack_channel_name(name: str) -> str:
    """Validate and normalize a Slack public channel name.

    Strips whitespace and a leading ``#``, lowercases, and checks Slack's
    naming rules (lowercase ``a-z0-9_-``, length ≤ 80). Does **not** add any
    product-specific prefix — callers/prompts supply the full name.
    """
    raw = (name or "").strip().lower().lstrip("#")
    raw = raw.strip("_-")
    if not raw:
        raise ValueError(
            "name must be a non-empty Slack channel name "
            "(e.g. 'bughunt_qa-agent_web_2026-07-22' or 'eng-updates')."
        )
    if len(raw) > _CHANNEL_NAME_MAX:
        raise ValueError(
            f"channel name {raw!r} is {len(raw)} chars; Slack allows at most "
            f"{_CHANNEL_NAME_MAX}."
        )
    if not _CHANNEL_NAME_RE.fullmatch(raw):
        raise ValueError(
            f"channel name {raw!r} is invalid — use only lowercase letters, "
            "digits, hyphens, and underscores."
        )
    return raw


def slack_create_channel(name: str) -> dict[str, Any]:
    """Create a public Slack channel with the given ``name``.

    Requires the ``channels:manage`` scope. The bot becomes a member as the
    channel creator (Slack default) — this tool does not join other channels.
    Registered on discovery only; not part of ``PHASE1_TOOLS``.

    Naming conventions (e.g. ``bughunt_…`` prefixes for bug-hunt channels) are
    owned by the calling prompt/skill, not this tool.

    Args:
        name: Full channel name (with or without a leading ``#``).

    Returns:
        A dict with ``ok``, ``created``, ``channel_id``, and ``name``.

    """
    channel_name = normalize_slack_channel_name(name)
    client = _client()
    try:
        response = client.conversations_create(name=channel_name, is_private=False)
    except SlackApiError as exc:
        error_code = exc.response.get("error", "")
        if error_code == "name_taken":
            raise RuntimeError(
                f"Slack channel #{channel_name} already exists. Pick a different "
                "name and call slack_create_channel again."
            ) from exc
        raise _slack_error(exc, f"creating channel #{channel_name}") from exc

    channel = response.get("channel") or {}
    channel_id = channel.get("id", "")
    if not channel_id:
        raise RuntimeError(
            f"Slack created #{channel_name} but returned no channel id — "
            "cannot continue."
        )
    return {
        "ok": True,
        "created": True,
        "channel_id": channel_id,
        "name": channel.get("name") or channel_name,
    }


def slack_invite_usergroup_members(
    channel_id: str, usergroup_id: str = ""
) -> dict[str, Any]:
    """Invite every member of a Slack user group into a channel.

    Requires the ``usergroups:read`` scope (to list members) and
    ``channels:manage`` (to invite). Registered on discovery only; not part of
    ``PHASE1_TOOLS``. This tool never triggers itself, holds no configured
    default, and reads no settings — the calling prompt/skill decides *when*
    to invoke it and *which* usergroup to pass (e.g. sourced from
    ``settings.BUGHUNT_SLACK_USERGROUP_ID`` via a skill placeholder, right
    after ``slack_create_channel`` for a new bughunt channel).

    Args:
        channel_id: Target channel ID (e.g. from ``slack_create_channel``).
        usergroup_id: Encoded Slack user group ID (e.g. ``S00000058``). Empty
            (the default) is a no-op — callers must supply a configured ID.

    Returns:
        A dict with ``ok``, ``channel_id``, ``usergroup_id``, and
        ``invited_count``. ``invited_count`` is 0 (no-op) when no usergroup ID
        is passed or the group has no members.

    """
    if not usergroup_id:
        return {
            "ok": True,
            "channel_id": channel_id,
            "usergroup_id": "",
            "invited_count": 0,
        }

    client = _client()
    try:
        members = client.usergroups_users_list(usergroup=usergroup_id).get("users", [])
    except SlackApiError as exc:
        raise _slack_error(exc, f"listing members of usergroup {usergroup_id}") from exc

    if not members:
        return {
            "ok": True,
            "channel_id": channel_id,
            "usergroup_id": usergroup_id,
            "invited_count": 0,
        }

    try:
        # force=True skips members already in the channel instead of failing
        # the whole call — conversations.invite is otherwise all-or-nothing.
        client.conversations_invite(channel=channel_id, users=members, force=True)
    except SlackApiError as exc:
        raise _slack_error(
            exc, f"inviting usergroup {usergroup_id} members", channel_id
        ) from exc

    return {
        "ok": True,
        "channel_id": channel_id,
        "usergroup_id": usergroup_id,
        "invited_count": len(members),
    }


def slack_archive_channel(channel_id: str) -> dict[str, Any]:
    """Archive a Slack channel.

    Requires the ``channels:manage`` scope and that the bot is a member of
    the channel. Registered on bughunt_agent only; not part of
    ``PHASE1_TOOLS``. Intended for use after a channel's contents have been
    escalated/consolidated elsewhere and the channel itself is no longer
    needed (e.g. a per-night bughunt channel once its pickup list has been
    posted to the product's permanent channel).

    Args:
        channel_id: The channel to archive.

    Returns:
        A dict with ``ok`` and ``channel_id``. Archiving an already-archived
        channel is reported as ``ok`` with ``already_archived: true`` rather
        than raising.

    """
    client = _client()
    _ensure_bot_is_member(client, channel_id)
    try:
        client.conversations_archive(channel=channel_id)
    except SlackApiError as exc:
        if exc.response.get("error", "") == "already_archived":
            return {"ok": True, "channel_id": channel_id, "already_archived": True}
        raise _slack_error(exc, f"archiving channel {channel_id}", channel_id) from exc

    return {"ok": True, "channel_id": channel_id}


# ---------------------------------------------------------------------------
# Phase 2 — gated on SLACK_EXTENDED_SCOPES_ENABLED (extended OAuth scopes).
# Implemented and unit-tested now; registered on agents only after the
# manifest scopes are approved and the app is reinstalled. See design.md D3.
# ---------------------------------------------------------------------------


def slack_get_reactions(channel_id: str, timestamp: str) -> dict[str, Any]:
    """Read the emoji reactions on a specific Slack message.

    Requires the ``reactions:read`` scope (Phase 2).

    Args:
        channel_id: The channel containing the message.
        timestamp: The message's ``ts`` value.

    Returns:
        A dict with ``channel_id``, ``timestamp``, ``reaction_count`` and
        ``reactions`` — one ``:emoji: xN (names)`` line per reaction, wrapped
        as untrusted external data.

    """
    client = _client()
    try:
        response = client.reactions_get(channel=channel_id, timestamp=timestamp)
    except SlackApiError as exc:
        raise _slack_error(exc, "reading reactions", channel_id) from exc

    reactions = (response.get("message") or {}).get("reactions", [])
    lines = []
    for reaction in reactions:
        users = [_resolve_user(client, uid) for uid in reaction.get("users", [])[:10]]
        lines.append(
            f":{reaction.get('name')}: x{reaction.get('count', 0)} ({', '.join(users)})"
        )

    return {
        "channel_id": channel_id,
        "timestamp": timestamp,
        "reaction_count": len(reactions),
        "reactions": wrap_untrusted(
            "\n".join(lines) or "(no reactions)", source="slack_reactions"
        ),
    }


def slack_search_emojis(query: str) -> dict[str, Any]:
    """Find custom workspace emojis whose name matches *query*.

    Requires the ``emoji:read`` scope (Phase 2). Only lists custom emojis —
    standard Unicode emojis (e.g. ``thumbsup``) are always available to
    ``slack_add_reaction`` and are not listed here.

    Args:
        query: Case-insensitive substring to match against emoji names.

    Returns:
        A dict with ``query``, ``match_count`` and ``emoji_names`` — matching
        custom emoji names (without colons), capped at 25.

    """
    client = _client()
    try:
        response = client.emoji_list()
    except SlackApiError as exc:
        raise _slack_error(exc, "listing emojis") from exc

    needle = query.strip().strip(":").lower()
    names = sorted(
        name for name in (response.get("emoji") or {}) if needle in name.lower()
    )[:_MAX_SEARCH_RESULTS]

    return {"query": query, "match_count": len(names), "emoji_names": names}


def slack_read_canvas(canvas_id: str) -> dict[str, Any]:
    """Read the content of a Slack canvas.

    Requires the ``canvases:read`` scope (Phase 2). A canvas is stored as a
    Slack file, so content is fetched via the file's private URL (Slack
    exposes no dedicated "get canvas content" endpoint).

    Args:
        canvas_id: The canvas ID (e.g. ``"F0123ABC"`` — canvas IDs are file IDs).

    Returns:
        A dict with ``canvas_id``, ``title`` and ``content`` — the canvas
        document content wrapped as untrusted external data.

    """
    client = _client()
    try:
        info = client.files_info(file=canvas_id)
    except SlackApiError as exc:
        raise _slack_error(exc, f"reading canvas {canvas_id}") from exc

    file: dict[str, Any] = info.get("file") or {}
    url = file.get("url_private_download") or file.get("url_private")
    if not url:
        raise RuntimeError(f"Canvas {canvas_id} has no downloadable content URL.")

    response = httpx.get(
        url,
        headers={"Authorization": f"Bearer {settings.SLACK_BOT_TOKEN}"},
        follow_redirects=True,
        timeout=30.0,
    )
    response.raise_for_status()
    text = response.content[:_MAX_FILE_BYTES].decode("utf-8", errors="replace")

    return {
        "canvas_id": canvas_id,
        "title": file.get("title") or file.get("name") or canvas_id,
        "content": wrap_untrusted(text, source="slack_canvas"),
    }


def slack_create_canvas(
    title: str, content_markdown: str, channel_id: str | None = None
) -> dict[str, Any]:
    """Create a Slack canvas, either standalone or attached to a channel.

    Requires the ``canvases:write`` scope (Phase 2). Note that standalone
    canvases require a paid Slack plan; free plans only support the single
    per-channel canvas.

    Args:
        title: The canvas title (ignored for channel canvases, which take the
            channel's name).
        content_markdown: The canvas body as markdown.
        channel_id: If given, creates/populates the *channel canvas* of this
            channel (the bot must be a member) instead of a standalone canvas.

    Returns:
        A dict with ``ok`` and ``canvas_id``.

    """
    client = _client()
    document_content = {"type": "markdown", "markdown": content_markdown}

    try:
        if channel_id:
            _ensure_bot_is_member(client, channel_id)
            response = client.conversations_canvases_create(
                channel_id=channel_id, document_content=document_content
            )
        else:
            response = client.canvases_create(
                title=title, document_content=document_content
            )
    except SlackApiError as exc:
        raise _slack_error(exc, "creating canvas", channel_id or "") from exc

    return {"ok": True, "canvas_id": response.get("canvas_id", "")}


def slack_update_canvas(canvas_id: str, content_markdown: str) -> dict[str, Any]:
    """Replace the content of an existing Slack canvas.

    Requires the ``canvases:write`` scope (Phase 2). This REPLACES the whole
    canvas body — read it first with ``slack_read_canvas`` if you need to
    preserve existing content.

    Args:
        canvas_id: The canvas ID to update.
        content_markdown: The new canvas body as markdown.

    Returns:
        A dict with ``ok`` and ``canvas_id``.

    """
    client = _client()
    try:
        client.canvases_edit(
            canvas_id=canvas_id,
            changes=[
                {
                    "operation": "replace",
                    "document_content": {
                        "type": "markdown",
                        "markdown": content_markdown,
                    },
                }
            ],
        )
    except SlackApiError as exc:
        raise _slack_error(exc, f"updating canvas {canvas_id}") from exc

    return {"ok": True, "canvas_id": canvas_id}


# Tool groups for agent registration (see slack_orchestrator/agent.py).
# ``slack_search_channels`` is feature-flagged off by default via
# ``settings.SLACK_SEARCH_CHANNELS_ENABLED``. It is prepended to the tool lists
# below only when the flag is on, so both the orchestrator and the read-only
# research agent pick up the gate from one place.
PHASE1_TOOLS = [
    *([slack_search_channels] if settings.SLACK_SEARCH_CHANNELS_ENABLED else []),
    slack_list_my_channels,
    slack_search_users,
    slack_read_user_profile,
    slack_list_channel_members,
    slack_read_file,
    slack_describe_image,
    slack_read_channel,
    slack_send_message,
    slack_schedule_message,
    slack_add_reaction,
]

# Only register these once the extended scopes are live — gate on
# settings.SLACK_EXTENDED_SCOPES_ENABLED at the registration site.
PHASE2_TOOLS = [
    slack_get_reactions,
    slack_search_emojis,
    slack_read_canvas,
    slack_create_canvas,
    slack_update_canvas,
]

# Read-only subsets for research / read-only agents. Every write path is
# excluded: no send, schedule, reaction-add, or canvas create/update. Used by
# slack_research_agent so it can look up and read the workspace but never post.
PHASE1_READONLY_TOOLS = [
    *([slack_search_channels] if settings.SLACK_SEARCH_CHANNELS_ENABLED else []),
    slack_list_my_channels,
    slack_search_users,
    slack_read_user_profile,
    slack_list_channel_members,
    slack_read_file,
    slack_describe_image,
    slack_read_channel,
]

# Read-only Phase 2 tools — gated on SLACK_EXTENDED_SCOPES_ENABLED like PHASE2_TOOLS.
PHASE2_READONLY_TOOLS = [
    slack_get_reactions,
    slack_search_emojis,
    slack_read_canvas,
]
