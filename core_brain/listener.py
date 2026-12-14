"""Background sync of Slack channels into Supabase (ts cursor + upsert + embedding flush)."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

_SlackT = TypeVar("_SlackT")

from postgrest.exceptions import APIError as PostgRESTAPIError
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

from core_brain.embedding import cast_to_pgvector, embed_texts
from core_brain.slack_thread import slack_thread_root_ts
from src.config.settings import settings
from src.logging import get_logger
from supabase import Client, create_client

logger = get_logger(__name__)

_listener: CoreBrainListener | None = None


def get_core_brain_listener() -> CoreBrainListener | None:
    """Return the process-global listener set by the application lifespan."""
    return _listener


def set_core_brain_listener(instance: CoreBrainListener | None) -> None:
    """Register or clear the process-global listener."""
    global _listener  # noqa: PLW0603
    _listener = instance


def _execute_with_retry(call: Callable[[], object], context: str = "") -> object:
    """Retry Supabase calls on transient errors."""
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
            logger.warning(
                "core_brain.listener: transient error%s attempt %d/%d sleep %.1fs: %s",
                f" [{context}]" if context else "",
                attempt + 1,
                max_retries + 1,
                backoff,
                last_error,
            )
            time.sleep(backoff)
    ctx = f" [{context}]" if context else ""
    raise RuntimeError(
        f"Supabase call failed after {max_retries + 1} attempts{ctx}: {last_error}"
    ) from last_error


def _ts_max(a: str | None, b: str) -> str:
    """Return the lexicographically greater Slack ts (same-length floats compare correctly)."""
    if a is None:
        return b
    try:
        return b if float(b) > float(a) else a
    except (TypeError, ValueError):
        return b if b > a else a


def _ts_gt(a: str, b: str | None) -> bool:
    """Return True if Slack timestamp ``a`` is strictly greater than ``b``."""
    if b is None:
        return True
    try:
        return float(a) > float(b)
    except (TypeError, ValueError):
        return a > b


def _slack_rate_limit_retry_delay(exc: SlackApiError) -> float | None:
    """Return seconds to wait before retrying if *exc* is a Slack rate limit, else None."""
    resp = getattr(exc, "response", None)
    if resp is None:
        return None
    status = getattr(resp, "status_code", None)
    if status == 429:
        headers = getattr(resp, "headers", None) or {}
        ra = headers.get("retry-after") or headers.get("Retry-After")
        if ra is not None:
            try:
                return min(120.0, max(0.5, float(ra)))
            except (TypeError, ValueError):
                pass
        return 2.0
    data = getattr(resp, "data", None) or {}
    if isinstance(data, dict) and data.get("error") == "ratelimited":
        return 2.0
    return None


class CoreBrainListener:
    """Poll Slack ``conversations.history``, upsert into Supabase, and flush embeddings."""

    def __init__(self) -> None:
        """Prepare Supabase and Slack clients when configuration allows."""
        self._client: Client | None = None
        self._slack: WebClient | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sync_lock = threading.Lock()
        self._debounce_lock = threading.Lock()
        self._debounce_timer: threading.Timer | None = None
        self._user_name_cache: dict[str, str] = {}
        self._slack_api_pace_lock = threading.Lock()
        self._slack_next_allowed_monotonic: float = 0.0
        if settings.CORE_AUTOMATION_SUPABASE_API_KEY:
            self._client = create_client(
                settings.CORE_AUTOMATION_SUPABASE_URL,
                settings.CORE_AUTOMATION_SUPABASE_API_KEY,
            )
        if settings.SLACK_BOT_TOKEN and settings.core_brain_slack_channel_ids:
            self._slack = WebClient(token=settings.SLACK_BOT_TOKEN)

    @property
    def enabled(self) -> bool:
        """True when Slack + Supabase + at least one channel are configured."""
        return bool(
            self._client and self._slack and settings.core_brain_slack_channel_ids
        )

    def _messages_table(self) -> str:
        return settings.CORE_BRAIN_MESSAGES_TABLE

    def _pointer_table(self) -> str:
        return settings.CORE_BRAIN_SYNC_POINTER_TABLE

    def _throttle_slack_web_api(self) -> None:
        """Enforce a minimum gap between Slack Web API calls (shared bot token with Bolt)."""
        min_s = float(settings.CORE_BRAIN_SLACK_API_MIN_INTERVAL_SECONDS)
        if min_s <= 0:
            return
        with self._slack_api_pace_lock:
            now = time.monotonic()
            wait = self._slack_next_allowed_monotonic - now
            if wait > 0:
                time.sleep(wait)
            self._slack_next_allowed_monotonic = time.monotonic() + min_s

    def _slack_web_api_call(
        self, fn: Callable[[], _SlackT], *, context: str
    ) -> _SlackT:
        """Run one Slack Web API call with pacing and rate-limit retries."""
        max_attempts = 8
        last_exc: SlackApiError | None = None
        for attempt in range(max_attempts):
            self._throttle_slack_web_api()
            try:
                return fn()
            except SlackApiError as exc:
                last_exc = exc
                delay = _slack_rate_limit_retry_delay(exc)
                if delay is not None and attempt + 1 < max_attempts:
                    logger.warning(
                        "core_brain slack rate limited; backing off before retry",
                        context=context,
                        attempt=attempt + 1,
                        sleep_seconds=delay,
                    )
                    time.sleep(delay)
                    continue
                raise
        assert last_exc is not None  # nosec B101
        raise last_exc

    def _verify_slack_channel_access(self) -> None:
        """Log auth scopes and per-channel membership for configured archive channels.

        The bot does NOT auto-join channels; a workspace member must invite it to
        every configured channel. Only **public** channels are supported — the
        Slack app is not granted ``groups:*`` scopes, so private channels are
        logged as an error at startup. If the bot is not a member,
        ``conversations.history`` returns empty results — this method surfaces
        that clearly in the logs so operators can invite the bot manually.
        """
        assert self._slack is not None  # nosec B101

        try:
            auth = self._slack_web_api_call(
                self._slack.auth_test,
                context="auth_test",
            )
            scopes = (
                (auth.headers.get("x-oauth-scopes") or "") if auth.get("ok") else ""
            )
            logger.info(
                "core_brain slack auth: bot_id=%s user=%s scopes=%s",
                auth.get("bot_id"),
                auth.get("user"),
                scopes,
            )
            needs = {"channels:history", "users:read"}
            granted = {s.strip() for s in scopes.split(",") if s.strip()}
            missing = needs - granted
            if missing:
                logger.warning(
                    "core_brain slack bot may be missing required scopes: %s (have: %s)",
                    missing,
                    granted & needs,
                )
        except SlackApiError:
            logger.exception("core_brain auth.test failed")

        for cid, name in settings.core_brain_slack_channels:
            label = name or cid
            try:
                info = self._slack_web_api_call(
                    lambda c=cid: self._slack.conversations_info(channel=c),
                    context=f"conversations_info:{cid}",
                )
                ch = info.get("channel") or {}
                logger.info(
                    "core_brain channel info: id=%s name=%s is_private=%s "
                    "is_member=%s is_archived=%s num_members=%s",
                    cid,
                    ch.get("name"),
                    ch.get("is_private"),
                    ch.get("is_member"),
                    ch.get("is_archived"),
                    ch.get("num_members"),
                )
                if not ch.get("is_member"):
                    logger.warning(
                        "core_brain bot is NOT a member of channel %s (%s) — "
                        "invite the bot manually; conversations.history will "
                        "return empty results until then",
                        cid,
                        label,
                    )
                if ch.get("is_private"):
                    logger.error(
                        "core_brain channel %s (%s) is PRIVATE — private "
                        "channels are not supported (the bot only has "
                        "channels:history / channels:read). Remove this "
                        "channel from CORE_BRAIN_CHANNELS.",
                        cid,
                        label,
                    )
            except SlackApiError:
                logger.exception("core_brain conversations.info failed for %s", cid)

    def _get_last_ts(self, channel_id: str) -> str | None:
        assert self._client is not None  # nosec B101

        def _q() -> object:
            return (
                self._client.table(self._pointer_table())
                .select("last_ts")
                .eq("channel_id", channel_id)
                .limit(1)
                .execute()
            )

        res = _execute_with_retry(_q, "get_pointer")
        rows = getattr(res, "data", None) or []
        if not rows:
            return None
        return rows[0].get("last_ts")

    def _set_last_ts(self, channel_id: str, last_ts: str) -> None:
        assert self._client is not None  # nosec B101
        row = {
            "channel_id": channel_id,
            "last_ts": last_ts,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

        def _q() -> object:
            return (
                self._client.table(self._pointer_table())
                .upsert(row, on_conflict="channel_id")
                .execute()
            )

        _execute_with_retry(_q, "set_pointer")

    def _resolve_sender_name(self, uid: str, msg: dict[str, Any]) -> str | None:
        """Return a human-readable sender name for a Slack message.

        For human senders (uid starts with ``U``), calls ``users.info`` once per
        unique uid and caches the result for the lifetime of this listener instance.
        Prefers ``profile.display_name``; falls back to ``profile.real_name``.

        For bot messages, extracts the name from the message payload directly
        (``bot_profile.name`` or ``username``) without an extra API call.

        Returns ``None`` when the name cannot be resolved (missing scope,
        API error, or empty uid).
        """
        if not uid:
            return None

        if uid.startswith("U") or uid.startswith("W"):
            # Human user — standard workspace IDs start with "U";
            # Enterprise Grid IDs start with "W".
            if uid in self._user_name_cache:
                return self._user_name_cache[uid]
            if self._slack is None:
                return None
            try:
                resp = self._slack_web_api_call(
                    lambda u=uid: self._slack.users_info(user=u),
                    context=f"users_info:{uid}",
                )
                profile = (resp.get("user") or {}).get("profile") or {}
                name = (
                    (profile.get("display_name") or "").strip()
                    or (profile.get("real_name") or "").strip()
                    or (profile.get("real_name_normalized") or "").strip()
                    or None
                )
            except SlackApiError:
                logger.warning(
                    "core_brain: could not resolve name for user_id=%s (users:read scope required)",
                    uid,
                )
                name = None
            except Exception:
                logger.warning(
                    "core_brain: unexpected error resolving name for user_id=%s",
                    uid,
                )
                name = None
            if name:
                self._user_name_cache[uid] = name
            return name

        # Bot message — name is already in the payload, no extra API call needed.
        bot_name: str = (
            (msg.get("bot_profile") or {}).get("name") or msg.get("username") or ""
        )
        return bot_name.strip() or None

    def _upsert_message(self, channel_id: str, msg: dict[str, Any]) -> None:
        assert self._client is not None  # nosec B101
        ts = msg.get("ts") or msg.get("thread_ts")
        if not ts:
            return
        uid = msg.get("user") or msg.get("bot_id") or ""
        text = msg.get("text") or ""
        mts = str(ts).strip()
        row = {
            "channel_id": channel_id,
            "message_ts": mts,
            "thread_root_ts": slack_thread_root_ts(msg, mts),
            "user_id": str(uid) if uid else None,
            "sender_name": self._resolve_sender_name(uid, msg),
            "text": text,
            "message_data": msg,
            "synced_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

        def _q() -> object:
            return (
                self._client.table(self._messages_table())
                .upsert(row, on_conflict="channel_id,message_ts")
                .execute()
            )

        _execute_with_retry(_q, f"upsert_msg:{channel_id}:{ts}")

    def _flush_embeddings(self, channel_id: str, upserted_ts: list[str]) -> None:
        """Embed upserted messages in batches and write vectors back to Supabase.

        Only runs when ``CORE_BRAIN_EMBEDDING_ENABLED`` is true. Rows that
        already have an embedding are skipped — the DB filter ``embedding IS NULL``
        ensures we never re-embed on re-deployment or incremental re-upsert.
        Rows with empty text are also skipped. Errors on individual batches are
        logged and do not raise so the caller's sync result is unaffected.
        """
        if not settings.CORE_BRAIN_EMBEDDING_ENABLED:
            return
        if not upserted_ts:
            return
        assert self._client is not None  # nosec B101

        batch_size = max(1, int(settings.CORE_BRAIN_EMBEDDING_BATCH_SIZE))
        table = self._messages_table()

        for i in range(0, len(upserted_ts), batch_size):
            batch_ts = upserted_ts[i : i + batch_size]
            try:
                # Only fetch rows that have no embedding yet so re-deployments
                # and incremental re-upserts do not trigger redundant API calls.
                def _fetch(ts_batch: list[str] = batch_ts) -> object:
                    return (
                        self._client.table(table)
                        .select("message_ts,text")
                        .eq("channel_id", channel_id)
                        .in_("message_ts", ts_batch)
                        .is_("embedding", "null")
                        .execute()
                    )

                res = _execute_with_retry(_fetch, f"embed_fetch:{channel_id}")
                rows: list[dict[str, Any]] = list(getattr(res, "data", None) or [])

                # Keep only rows with non-empty text
                to_embed = [
                    (r["message_ts"], r["text"])
                    for r in rows
                    if (r.get("text") or "").strip()
                ]
                if not to_embed:
                    continue

                ts_list = [t for t, _ in to_embed]
                text_list = [t for _, t in to_embed]

                vectors = embed_texts(text_list)

                # Write embeddings back one-by-one (upsert on PK)
                for mts, vec in zip(ts_list, vectors):
                    pg_vec = cast_to_pgvector(vec)

                    def _update(_mts: str = mts, _vec: str = pg_vec) -> object:
                        return (
                            self._client.table(table)
                            .update({"embedding": _vec})
                            .eq("channel_id", channel_id)
                            .eq("message_ts", _mts)
                            .execute()
                        )

                    try:
                        _execute_with_retry(_update, f"embed_update:{channel_id}:{mts}")
                    except Exception:
                        logger.exception(
                            "core_brain embedding update failed channel=%s ts=%s",
                            channel_id,
                            mts,
                        )

                logger.debug(
                    "core_brain embedding flush: channel=%s batch=%d/%d embedded=%d",
                    channel_id,
                    i // batch_size + 1,
                    -(-len(upserted_ts) // batch_size),
                    len(to_embed),
                )

            except Exception:
                logger.exception(
                    "core_brain embedding flush failed channel=%s batch_start=%d",
                    channel_id,
                    i,
                )

    def _sync_thread_replies(
        self, channel_id: str, thread_ts: str, oldest: str | None
    ) -> list[str]:
        """Fetch replies added since ``oldest`` for one Slack thread and upsert them.

        ``conversations.history`` only returns top-level messages, so new replies on
        old threads are never surfaced there.  This method fills that gap by calling
        ``conversations.replies`` whenever a thread parent seen in the history page
        has a ``latest_reply`` newer than the sync pointer.

        The parent message itself (first item in the replies response, same ts as
        ``thread_ts``) is skipped because it was already upserted by the caller.

        Returns:
            List of ``message_ts`` values that were successfully upserted.

        """
        assert self._slack is not None  # nosec B101
        upserted: list[str] = []
        cursor: str | None = None

        try:
            while True:
                kwargs: dict[str, Any] = {
                    "channel": channel_id,
                    "ts": thread_ts,
                    "limit": 200,
                }
                if oldest:
                    kwargs["oldest"] = oldest
                if cursor:
                    kwargs["cursor"] = cursor

                resp = self._slack_web_api_call(
                    lambda kw=kwargs: self._slack.conversations_replies(**kw),
                    context=f"replies:{channel_id}:{thread_ts}",
                )
                if not resp.get("ok"):
                    logger.warning(
                        "core_brain conversations.replies failed channel=%s thread=%s: %s",
                        channel_id,
                        thread_ts,
                        resp.get("error", "unknown"),
                    )
                    break

                messages: list[dict[str, Any]] = resp.get("messages") or []
                for msg in messages:
                    mts = msg.get("ts")
                    if not mts:
                        continue
                    if str(mts) == str(thread_ts):
                        continue  # parent already upserted by caller
                    try:
                        self._upsert_message(channel_id, msg)
                        upserted.append(str(mts))
                    except Exception:
                        logger.exception(
                            "core_brain upsert reply failed channel=%s ts=%s — skipping",
                            channel_id,
                            mts,
                        )

                cursor = (resp.get("response_metadata") or {}).get("next_cursor")
                if not cursor:
                    break

        except SlackApiError as e:
            logger.error(
                "core_brain Slack API error fetching replies channel=%s thread=%s: %s",
                channel_id,
                thread_ts,
                e,
            )

        return upserted

    def _upsert_page(
        self,
        channel_id: str,
        messages: list[dict[str, Any]],
        last_ts: str | None,
    ) -> tuple[list[str], int, str | None]:
        """Upsert a single page of messages and their thread replies.

        Returns ``(upserted_ts, skipped, max_seen)`` for the page.
        """
        upserted_ts: list[str] = []
        skipped = 0
        max_seen: str | None = None

        for msg in messages:
            mts = msg.get("ts")
            try:
                self._upsert_message(channel_id, msg)
                if mts:
                    max_seen = _ts_max(max_seen, str(mts))
                    upserted_ts.append(str(mts))
            except Exception:
                logger.exception(
                    "core_brain upsert failed channel=%s ts=%s — skipping",
                    channel_id,
                    mts,
                )
                skipped += 1
                continue

            if (
                settings.CORE_BRAIN_SYNC_THREAD_REPLIES
                and mts
                and int(msg.get("reply_count") or 0) > 0
            ):
                latest_reply = str(msg.get("latest_reply") or "")
                if latest_reply and _ts_gt(latest_reply, last_ts):
                    reply_ts = self._sync_thread_replies(channel_id, str(mts), last_ts)
                    upserted_ts.extend(reply_ts)

        return upserted_ts, skipped, max_seen

    def _sync_one_channel(self, channel_id: str) -> dict[str, Any]:
        """Sync a single Slack channel page-by-page; advance pointer only at the end.

        Each page fetched from Slack is upserted immediately so memory stays
        bounded to one page (~200 messages) regardless of lookback window size.
        The upsert uses ``ON CONFLICT`` so duplicates from retried runs are safe.
        The sync pointer is advanced only after every page succeeds.

        First-run strategy: do NOT pass ``oldest`` to the Slack API (some channel
        types return empty results when ``oldest`` is a computed float timestamp).
        Instead, paginate from newest to oldest with no server-side filter and
        apply the lookback cutoff client-side, stopping once the oldest message on
        a page predates the configured window.  Subsequent (incremental) runs pass
        ``oldest=last_ts`` to Slack directly, which is always a real message ts and
        works reliably.
        """
        assert self._slack is not None  # nosec B101
        last_ts = self._get_last_ts(channel_id)

        # Incremental run: pass last_ts as the server-side oldest filter.
        # First run: no server-side filter; apply lookback cutoff client-side so
        # that Slack channel quirks with computed float timestamps are avoided.
        oldest: str | None = last_ts
        lookback_cutoff: str | None = None
        if not last_ts:
            lookback_cutoff = str(
                time.time() - float(settings.CORE_BRAIN_INITIAL_LOOKBACK_SECONDS)
            )

        logger.info(
            "core_brain sync start: channel=%s stored_pointer=%s "
            "lookback_cutoff=%s lookback_seconds=%s",
            channel_id,
            last_ts,
            lookback_cutoff,
            settings.CORE_BRAIN_INITIAL_LOOKBACK_SECONDS,
        )

        cursor: str | None = None
        pages = 0
        max_pages = settings.CORE_BRAIN_SYNC_MAX_PAGES_PER_RUN
        max_seen: str | None = last_ts
        total = 0
        skipped = 0

        try:
            while pages < max_pages:
                kwargs: dict[str, Any] = {
                    "channel": channel_id,
                    "limit": min(200, settings.CORE_BRAIN_SYNC_PAGE_SIZE),
                }
                if oldest:
                    kwargs["oldest"] = oldest
                if cursor:
                    kwargs["cursor"] = cursor

                resp = self._slack_web_api_call(
                    lambda kw=kwargs: self._slack.conversations_history(**kw),
                    context=f"history:{channel_id}:p{pages + 1}",
                )
                if not resp.get("ok"):
                    return {
                        "ok": False,
                        "channel_id": channel_id,
                        "error": resp.get("error", "unknown"),
                    }

                # Filter qualifying messages for this page.
                raw_messages: list[dict[str, Any]] = resp.get("messages") or []
                filtered_subtypes: dict[str, int] = {}
                page_accepted: list[dict[str, Any]] = []
                for msg in raw_messages:
                    if msg.get("type") != "message":
                        filtered_subtypes["non_message_type"] = (
                            filtered_subtypes.get("non_message_type", 0) + 1
                        )
                        continue
                    subtype = msg.get("subtype")
                    if subtype in ("channel_join", "channel_leave", "channel_topic"):
                        filtered_subtypes[subtype or "none"] = (
                            filtered_subtypes.get(subtype or "none", 0) + 1
                        )
                        continue
                    # On first run, skip messages outside the lookback window.
                    if lookback_cutoff and not _ts_gt(
                        str(msg.get("ts") or "0"), lookback_cutoff
                    ):
                        continue
                    page_accepted.append(msg)

                has_more = bool(
                    (resp.get("response_metadata") or {}).get("next_cursor")
                )
                logger.info(
                    "core_brain sync page: channel=%s page=%d raw=%d accepted=%d "
                    "filtered=%s has_more=%s",
                    channel_id,
                    pages + 1,
                    len(raw_messages),
                    len(page_accepted),
                    filtered_subtypes or None,
                    has_more,
                )

                # Upsert this page immediately — keeps memory bounded.
                if page_accepted:
                    page_ts, page_skipped, page_max = self._upsert_page(
                        channel_id, page_accepted, last_ts
                    )
                    total += len(page_ts)
                    skipped += page_skipped
                    if page_max:
                        max_seen = _ts_max(max_seen, page_max)

                    self._flush_embeddings(channel_id, page_ts)

                cursor = (resp.get("response_metadata") or {}).get("next_cursor")
                pages += 1

                # On first run, stop paginating once we've gone back past the
                # lookback cutoff — the oldest message on this page (Slack
                # returns newest-first, so the last item) predates the window.
                if lookback_cutoff and raw_messages:
                    oldest_on_page = str(raw_messages[-1].get("ts") or "0")
                    if not _ts_gt(oldest_on_page, lookback_cutoff):
                        logger.info(
                            "core_brain sync: reached lookback cutoff at page=%d "
                            "oldest_on_page=%s cutoff=%s — stopping pagination",
                            pages,
                            oldest_on_page,
                            lookback_cutoff,
                        )
                        break

                if not cursor:
                    break

            # Advance the pointer only after all pages have been processed
            # so an interrupted run re-fetches from the same point.
            if max_seen and max_seen != last_ts:
                self._set_last_ts(channel_id, max_seen)

            if not last_ts and total == 0 and pages > 0:
                logger.warning(
                    "core_brain first-run sync returned 0 messages for channel=%s "
                    "(lookback_cutoff=%s, pages_fetched=%d). Verify the Slack bot "
                    "token has the channels:history scope, the channel is public "
                    "(private channels are not supported), and the channel has "
                    "messages in the lookback window (%s seconds).",
                    channel_id,
                    lookback_cutoff,
                    pages,
                    settings.CORE_BRAIN_INITIAL_LOOKBACK_SECONDS,
                )

            logger.info(
                "core_brain channel sync done: channel=%s pages=%d upserted=%d skipped=%d last_ts=%s",
                channel_id,
                pages,
                total,
                skipped,
                max_seen,
            )
            return {
                "ok": True,
                "channel_id": channel_id,
                "pages": pages,
                "messages_upserted": total,
                "messages_skipped": skipped,
                "last_ts": max_seen,
            }
        except SlackApiError as e:
            logger.error("core_brain_slack_api_error", channel_id=channel_id, error=e)
            return {"ok": False, "channel_id": channel_id, "error": str(e)}
        except Exception:
            logger.exception("core_brain sync error channel=%s", channel_id)
            return {"ok": False, "channel_id": channel_id, "error": "unexpected error"}

    def sync(self) -> dict[str, Any]:
        """Fetch new messages for every configured channel. Thread-safe."""
        if not self.enabled:
            return {"ok": False, "reason": "core_brain listener not fully configured"}

        with self._sync_lock:
            channels_cfg = settings.core_brain_slack_channels
            if not channels_cfg:
                return {"ok": False, "reason": "no Core Brain channels configured"}

            results: list[dict[str, Any]] = []
            total_msgs = 0
            all_ok = True
            for cid, _name in channels_cfg:
                one = self._sync_one_channel(cid)
                results.append(one)
                if one.get("ok"):
                    total_msgs += int(one.get("messages_upserted") or 0)
                else:
                    all_ok = False

            return {
                "ok": all_ok,
                "channels": results,
                "messages_upserted": total_msgs,
            }

    def _sync_safe_log(self) -> None:
        """Run ``sync()`` for event-driven triggers; log failures without raising."""
        try:
            result = self.sync()
            if not result.get("ok"):
                logger.warning("core_brain_event_driven_sync", result=result)
        except Exception:
            logger.exception("core_brain event-driven sync crashed")

    def notify_slack_channel_activity(self) -> None:
        """Debounce and schedule a background sync after new/edited messages in Slack.

        Safe to call from HTTP handlers; returns immediately. Uses
        ``CORE_BRAIN_EVENT_SYNC_DEBOUNCE_SECONDS`` (0 = one thread per call, no debounce).
        """
        if not self.enabled:
            return
        debounce = float(settings.CORE_BRAIN_EVENT_SYNC_DEBOUNCE_SECONDS)

        def _run() -> None:
            self._sync_safe_log()

        if debounce <= 0:
            threading.Thread(
                target=_run,
                name="core-brain-slack-event-sync",
                daemon=True,
            ).start()
            return

        with self._debounce_lock:
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
                self._debounce_timer = None

            def _debounced() -> None:
                with self._debounce_lock:
                    self._debounce_timer = None
                _run()

            timer = threading.Timer(debounce, _debounced)
            timer.daemon = True
            self._debounce_timer = timer
            timer.start()

    def _poll_loop(self) -> None:
        # Slack Web API verification can block on network/retries; keep it off the
        # FastAPI startup path by running it here (same daemon thread as sync()).
        try:
            self._verify_slack_channel_access()
        except Exception:
            logger.exception("core_brain_slack_channel_verify_failed")

        interval = max(5, int(settings.CORE_BRAIN_POLL_INTERVAL_SECONDS))
        while not self._stop.is_set():
            try:
                result = self.sync()
                if result.get("ok"):
                    logger.info("core_brain_sync", result=result)
                else:
                    logger.warning("core_brain_sync_failed", result=result)
            except Exception:
                logger.exception("core_brain sync crashed")
            self._stop.wait(interval)

    def start(self) -> None:
        """Start background polling thread."""
        if not self.enabled:
            logger.info(
                "Core Brain listener disabled "
                "(set CORE_BRAIN_CHANNELS JSON array, SLACK_BOT_TOKEN, "
                "CORE_AUTOMATION_SUPABASE_API_KEY)"
            )
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._poll_loop,
            name="core-brain-slack-sync",
            daemon=True,
        )
        self._thread.start()
        ids = settings.core_brain_slack_channel_ids
        logger.info(
            "Core Brain listener started (channels=%s, count=%d, interval=%ss, embeddings=%s)",
            ids,
            len(ids),
            settings.CORE_BRAIN_POLL_INTERVAL_SECONDS,
            settings.CORE_BRAIN_EMBEDDING_ENABLED,
        )

    def stop(self) -> None:
        """Stop background thread."""
        self._stop.set()
        with self._debounce_lock:
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
                self._debounce_timer = None
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=15.0)
        self._thread = None
