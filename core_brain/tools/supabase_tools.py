"""Supabase-backed tools for querying archived Slack messages."""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Sequence
from typing import Any

from postgrest.exceptions import APIError as PostgRESTAPIError

from core_brain.embedding import embed_texts
from src.config.settings import settings
from src.logging import get_logger
from src.search.hybrid import (
    core_brain_fts_rpc_params,
    core_brain_hybrid_rpc_params,
)
from supabase import Client, create_client

logger = get_logger(__name__)

_client: Client | None = None


def _get_client() -> Client:
    global _client  # noqa: PLW0603
    if _client is None:
        if not settings.CORE_AUTOMATION_SUPABASE_API_KEY:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY is required for Core Brain tools."
            )
        _client = create_client(
            settings.CORE_AUTOMATION_SUPABASE_URL,
            settings.CORE_AUTOMATION_SUPABASE_API_KEY,
        )
    return _client


def _execute_with_retry(call: Callable[[], object], context: str = "") -> object:
    max_retries = settings.SUPABASE_MAX_RETRIES
    backoff_base = settings.SUPABASE_BACKOFF_BASE
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return call()
        except PostgRESTAPIError as exc:
            if exc.code and str(exc.code).startswith("4"):
                raise
            last_error = exc
        except OSError as exc:
            last_error = exc
        if attempt < max_retries:
            backoff = backoff_base * (2**attempt) + random.uniform(0, backoff_base)  # nosec B311
            time.sleep(backoff)
    raise RuntimeError(
        f"Supabase call failed after {max_retries + 1} attempts [{context}]: {last_error}"
    ) from last_error


def _allowed_channel_ids() -> list[str]:
    return settings.core_brain_slack_channel_ids


def _channel_id_to_name() -> dict[str, str]:
    return {cid: (name or cid) for cid, name in settings.core_brain_slack_channels}


def _thread_key_for_row(row: dict[str, Any]) -> tuple[str, str] | None:
    """Return (channel_id, thread_root_ts) for grouping; None if unusable."""
    cid = str(row.get("channel_id") or "").strip()
    mts = str(row.get("message_ts") or "").strip()
    if not cid or not mts:
        return None
    tr = str(row.get("thread_root_ts") or "").strip()
    if not tr:
        tr = mts
    return cid, tr


def _fetch_thread_messages(
    client: Client,
    table: str,
    channel_id: str,
    thread_root_ts: str,
    per_thread_limit: int,
) -> list[dict[str, Any]]:
    """All archived messages in one Slack thread, oldest first."""

    def _q() -> object:
        return (
            client.table(table)
            .select(
                "channel_id,message_ts,thread_root_ts,user_id,sender_name,text,synced_at"
            )
            .eq("channel_id", channel_id)
            .eq("thread_root_ts", thread_root_ts)
            .order("message_ts", desc=False)
            .limit(per_thread_limit)
            .execute()
        )

    res = _execute_with_retry(_q, "thread_ctx")
    return list(getattr(res, "data", None) or [])


def _resolve_channel_filter(channel_id: str) -> tuple[list[str] | None, str | None]:
    """Return (ids_to_query, error_message). ids None means misconfiguration."""
    allowed = _allowed_channel_ids()
    if not allowed:
        return (
            None,
            "No Core Brain channels configured (set CORE_BRAIN_CHANNELS to a JSON array).",
        )
    cid = channel_id.strip()
    if cid:
        if cid not in allowed:
            return None, "channel_id is not in the configured Core Brain channel list."
        return [cid], None
    return allowed, None


def _expand_thread_contexts(
    client: Client,
    table: str,
    rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Expand each distinct thread from the matched rows into full conversation context."""
    per_thread = max(1, min(200, int(settings.CORE_BRAIN_THREAD_CONTEXT_MAX_MESSAGES)))
    seen_threads: set[tuple[str, str]] = set()
    thread_contexts: list[dict[str, Any]] = []
    for r in rows:
        key = _thread_key_for_row(r)
        if key is None or key in seen_threads:
            continue
        seen_threads.add(key)
        cid, tr = key
        msgs = _fetch_thread_messages(client, table, cid, tr, per_thread)
        hit_ts = {
            str(x.get("message_ts"))
            for x in rows
            if _thread_key_for_row(x) == key and x.get("message_ts")
        }
        thread_contexts.append(
            {
                "channel_id": cid,
                "thread_root_ts": tr,
                "matching_message_ts": sorted(hit_ts),
                "messages": msgs,
                "message_count": len(msgs),
            }
        )
    return thread_contexts


def query_core_brain_messages(
    query: str = "",
    channel_id: str = "",
    sender_name: str = "",
    limit: int = 40,
    include_thread_context: bool = True,
) -> dict[str, Any]:
    """Search archived Slack messages using hybrid FTS + semantic ranking (RRF).

    Pass the user's natural-language question as ``query``. The tool embeds it and
    calls the ``hybrid_match_core_brain_messages`` Postgres RPC to combine full-text
    and embedding similarity. An empty ``query`` returns the most recent ``limit``
    messages instead (useful for "what was discussed recently?").

    Omit ``channel_id`` to search all configured archive channels; pass it to scope
    the search to one channel (must match a configured ID).

    Pass ``sender_name`` to filter results to messages sent by a specific person
    (case-insensitive partial match on the stored display/real name, e.g. ``"sample"``
    matches ``"Sample User"``).

    When ``include_thread_context`` is true (default), each distinct Slack thread among
    the hits is expanded into full chronological order in ``thread_contexts``, so you
    can see the surrounding conversation and who said what.

    Args:
        query: Natural-language question or topic (include ticket IDs for exact FTS matches).
               Leave empty to fetch the most recent messages without a search call.
        channel_id: Optional Slack channel ID to restrict the search to one archive.
        sender_name: Optional sender name filter (case-insensitive partial match).
                     Leave empty to return messages from all senders.
        limit: Maximum number of messages to return (capped at 100).
        include_thread_context: If true, load full threads for matched rows.

    Returns:
        A dict with:
        - ``rows``: list of matched messages (each includes ``channel_id``,
          ``message_ts``, ``thread_root_ts``, ``user_id``, ``sender_name``,
          ``text``, ``synced_at``, ``hybrid_score``, and ``similarity`` when a search
          was performed).
        - ``thread_contexts``: list of expanded threads (when ``include_thread_context``).
        - ``count``: number of rows returned.
        - ``error``: present only when a configuration or API error occurred.

    """
    lim = max(1, min(100, int(limit)))
    ids, err = _resolve_channel_filter(channel_id)
    if err or ids is None:
        return {
            "rows": [],
            "thread_contexts": [],
            "count": 0,
            "error": err or "configuration error",
        }

    client = _get_client()
    table = settings.CORE_BRAIN_MESSAGES_TABLE
    rows: list[dict[str, Any]] = []

    if query.strip():
        filter_channel = ids[0] if len(ids) == 1 else None
        filter_sender = sender_name.strip() or None
        rpc_rows: list[dict[str, Any]] = []

        if settings.CORE_BRAIN_EMBEDDING_ENABLED:
            try:
                vec = embed_texts([query.strip()])[0]

                def _hybrid_rpc() -> object:
                    return client.rpc(
                        "hybrid_match_core_brain_messages",
                        core_brain_hybrid_rpc_params(
                            query,
                            vec,
                            match_count=lim,
                            filter_channel=filter_channel,
                            filter_sender=filter_sender,
                        ),
                    ).execute()

                res = _execute_with_retry(_hybrid_rpc, "hybrid_query")
                rpc_rows = list(getattr(res, "data", None) or [])
            except Exception:
                logger.exception("core_brain hybrid search failed; falling back to FTS")

        if not rpc_rows:

            def _fts_rpc() -> object:
                return client.rpc(
                    "fts_match_core_brain_messages",
                    core_brain_fts_rpc_params(
                        query,
                        match_count=lim,
                        filter_channel=filter_channel,
                        filter_sender=filter_sender,
                    ),
                ).execute()

            res = _execute_with_retry(_fts_rpc, "fts_query")
            rpc_rows = list(getattr(res, "data", None) or [])

        if filter_channel is None:
            ids_set = set(ids)
            rpc_rows = [r for r in rpc_rows if r.get("channel_id") in ids_set]
        rows = [
            {
                "channel_id": r.get("channel_id"),
                "message_ts": r.get("message_ts"),
                "thread_root_ts": r.get("thread_root_ts"),
                "user_id": r.get("user_id"),
                "sender_name": r.get("sender_name"),
                "text": r.get("text"),
                "synced_at": r.get("synced_at"),
                "similarity": r.get("similarity"),
                "hybrid_score": r.get("hybrid_score"),
                "fts_rank": r.get("fts_rank"),
            }
            for r in rpc_rows
        ]
    else:
        # Recency path: return most recent messages (no embedding needed)
        def _recent() -> object:
            q = (
                client.table(table)
                .select(
                    "channel_id,message_ts,thread_root_ts,user_id,sender_name,text,synced_at"
                )
                .in_("channel_id", ids)
            )
            if sender_name.strip():
                q = q.ilike("sender_name", f"%{sender_name.strip()}%")
            return q.order("synced_at", desc=True).limit(lim).execute()

        res = _execute_with_retry(_recent, "recent_messages")
        raw: list[dict[str, Any]] = list(getattr(res, "data", None) or [])
        rows = [
            {
                "channel_id": r.get("channel_id"),
                "message_ts": r.get("message_ts"),
                "thread_root_ts": r.get("thread_root_ts"),
                "user_id": r.get("user_id"),
                "sender_name": r.get("sender_name"),
                "text": r.get("text"),
                "synced_at": r.get("synced_at"),
                "similarity": None,
            }
            for r in raw
        ]

    thread_contexts: list[dict[str, Any]] = []
    if include_thread_context and rows:
        thread_contexts = _expand_thread_contexts(client, table, rows)

    return {"rows": rows, "thread_contexts": thread_contexts, "count": len(rows)}


def _count_messages_for_channel(client: Client, msg_table: str, cid: str) -> int | None:
    def _cnt() -> object:
        return (
            client.table(msg_table)
            .select("message_ts", count="exact")
            .eq("channel_id", cid)
            .execute()
        )

    try:
        cnt = _execute_with_retry(_cnt, "count_msgs")
        return getattr(cnt, "count", None)
    except (PostgRESTAPIError, RuntimeError):
        return None


def get_core_brain_sync_status(channel_id: str = "") -> dict[str, Any]:
    """Return sync pointers for archived Slack channel(s).

    Args:
        channel_id: If set, return status for that channel only (must be configured).

    Returns:
        For one channel (explicit ``channel_id`` or exactly one configured channel):
        ``channel_id``, ``channel_name``, ``last_ts``, ``updated_at``, ``message_count``.
        For multiple configured channels with no ``channel_id``: ``channels`` list of those
        dicts plus ``configured_count``.

    """
    allowed = _allowed_channel_ids()
    if not allowed:
        return {"error": "No Core Brain channels configured."}

    names = _channel_id_to_name()
    client = _get_client()
    ptr_table = settings.CORE_BRAIN_SYNC_POINTER_TABLE
    msg_table = settings.CORE_BRAIN_MESSAGES_TABLE

    cid_filter = channel_id.strip()
    if cid_filter:
        if cid_filter not in allowed:
            return {
                "error": "channel_id is not in the configured Core Brain channel list."
            }
        query_ids = [cid_filter]
    else:
        query_ids = allowed

    def _ptr_many() -> object:
        return (
            client.table(ptr_table)
            .select("channel_id,last_ts,updated_at")
            .in_("channel_id", query_ids)
            .execute()
        )

    ptr = _execute_with_retry(_ptr_many, "sync_ptr")
    pdata: list[dict[str, Any]] = getattr(ptr, "data", None) or []
    by_id = {row.get("channel_id"): row for row in pdata if row.get("channel_id")}

    def one_status(cid: str) -> dict[str, Any]:
        row = by_id.get(cid, {})
        return {
            "channel_id": cid,
            "channel_name": names.get(cid, cid),
            "last_ts": row.get("last_ts"),
            "updated_at": row.get("updated_at"),
            "message_count": _count_messages_for_channel(client, msg_table, cid),
        }

    if len(query_ids) == 1 and (cid_filter or len(allowed) == 1):
        cid0 = query_ids[0]
        st = one_status(cid0)
        return {
            "channel_id": st["channel_id"],
            "channel_name": st["channel_name"],
            "last_ts": st["last_ts"],
            "updated_at": st["updated_at"],
            "message_count": st["message_count"],
        }

    channels = [one_status(cid) for cid in query_ids]
    return {"channels": channels, "configured_count": len(channels)}


def core_brain_bundle(*, extras: Sequence[Any] = ()) -> list[Any]:
    """Return the standard Core Brain Slack-archive tool bundle.

    Includes :func:`query_core_brain_messages` and
    :func:`get_core_brain_sync_status` in canonical order, plus any caller-
    supplied *extras*.

    Args:
        extras: Optional additional tools to append after the standard set.

    Returns:
        list: Flat list of Core Brain tools ready for use with
              :func:`src.tools.bundles.combine_tool_bundles`.

    """
    from src.tools.async_offload import offload_sync_tool  # noqa: PLC0415

    return [
        offload_sync_tool(tool)
        for tool in (
            query_core_brain_messages,
            get_core_brain_sync_status,
            *extras,
        )
    ]
