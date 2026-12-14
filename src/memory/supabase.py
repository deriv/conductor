"""Supabase-backed ADK long-term memory service."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from typing import Any, override

import httpx
from cachetools import LRUCache
from google.adk.memory._utils import format_timestamp
from google.adk.memory.base_memory_service import (
    BaseMemoryService,
    SearchMemoryResponse,
)
from google.adk.memory.memory_entry import MemoryEntry
from google.adk.sessions.session import Session
from google.genai import types

from src.config.settings import settings
from src.logging import get_logger
from src.memory.embedding import cast_to_pgvector, embed_query, embed_texts
from src.search.hybrid import memory_fts_rpc_params, memory_hybrid_rpc_params
from src.supabase.retry import _execute_with_retry
from supabase import Client, create_client

logger = get_logger(__name__)

_SESSION_CACHE_MAX_SIZE = 10_000


def _has_content_parts(message_data: dict[str, Any]) -> bool:
    """Return True when message_data has content.parts (InMemoryMemoryService parity)."""
    content = message_data.get("content")
    if not isinstance(content, dict):
        return False
    parts = content.get("parts")
    return bool(parts)


def _message_text(message_data: dict[str, Any]) -> str:
    content = message_data.get("content") or {}
    parts = content.get("parts") or []
    texts: list[str] = []
    for part in parts:
        if isinstance(part, dict) and part.get("text"):
            texts.append(str(part["text"]))
    return " ".join(texts)


def _timestamp_from_message(
    message_data: dict[str, Any], row_timestamp: str | None
) -> str:
    event_ts = message_data.get("timestamp")
    if isinstance(event_ts, int | float):
        return format_timestamp(float(event_ts))
    if row_timestamp:
        try:
            return datetime.fromisoformat(row_timestamp).isoformat()
        except ValueError:
            return row_timestamp
    return datetime.now(UTC).isoformat()


def _memory_entry_from_row(
    message_data: dict[str, Any],
    row_timestamp: str | None,
) -> MemoryEntry | None:
    if not isinstance(message_data, dict) or not _has_content_parts(message_data):
        return None
    content = types.Content.model_validate(message_data["content"])
    return MemoryEntry(
        content=content,
        author=message_data.get("author"),
        timestamp=_timestamp_from_message(message_data, row_timestamp),
    )


def _build_index_target(
    rows: list[dict[str, Any]],
) -> tuple[dict[str, str], list[str]]:
    """Return indexable message_id→search_text map and all session message ids."""
    target: dict[str, str] = {}
    all_ids: list[str] = []
    for row in rows:
        message_id = row.get("id")
        if not message_id:
            continue
        all_ids.append(message_id)
        message_data = row.get("message_data")
        if not isinstance(message_data, dict) or not _has_content_parts(message_data):
            continue
        search_text = _message_text(message_data).strip()
        if search_text:
            target[message_id] = search_text
    return target, all_ids


def _fingerprint_index(target: dict[str, str]) -> str:
    """Stable hash of the indexable session snapshot (DB-backed content)."""
    payload = sorted(target.items())
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


class SupabaseMemoryService(BaseMemoryService):
    """Persistent memory service indexing ``storage_messages`` via ``storage_memories``."""

    def __init__(self, supabase_url: str, supabase_api_key: str) -> None:
        self.supabase_url = supabase_url
        self.supabase_api_key = supabase_api_key
        self.supabase_client: Client = create_client(supabase_url, supabase_api_key)
        self._save_locks: LRUCache[str, asyncio.Lock] = LRUCache(
            maxsize=_SESSION_CACHE_MAX_SIZE
        )
        self._last_saved_fingerprint: LRUCache[str, str] = LRUCache(
            maxsize=_SESSION_CACHE_MAX_SIZE
        )
        self._force_http1()

    def _session_key(self, session: Session) -> str:
        return f"{session.app_name}:{session.user_id}:{session.id}"

    def _get_save_lock(self, key: str) -> asyncio.Lock:
        return self._save_locks.setdefault(key, asyncio.Lock())

    def _force_http1(self) -> None:
        """Downgrade postgrest to HTTP/1.1 (same rationale as SupabaseSessionService)."""
        try:
            old: httpx.Client = self.supabase_client.postgrest.session  # type: ignore[attr-defined]
            timeout = httpx.Timeout(settings.SUPABASE_HTTP_TIMEOUT)
            self.supabase_client.postgrest.session = httpx.Client(  # type: ignore[attr-defined]
                base_url=str(old.base_url),
                headers=dict(old.headers),
                http2=False,
                follow_redirects=True,
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "supabase_memory: could not patch postgrest session to HTTP/1.1: %s",
                exc,
            )

    async def _load_session_rows(self, session: Session) -> list[dict[str, Any]]:
        messages_res = await _execute_with_retry(
            self.supabase_client.table("storage_messages")
            .select("id, message_data")
            .eq("app_name", session.app_name)
            .eq("user_email", session.user_id)
            .eq("session_id", session.id)
            .execute,
            "add_session_to_memory:select_messages",
        )
        return list(messages_res.data or [])

    async def _flush_embeddings(self, message_ids: list[str]) -> None:
        """Embed indexed memory rows in batches (Core Brain listener pattern)."""
        if not settings.ADK_MEMORY_EMBEDDING_ENABLED or not message_ids:
            return

        batch_size = max(1, int(settings.ADK_MEMORY_EMBEDDING_BATCH_SIZE))

        for i in range(0, len(message_ids), batch_size):
            batch_ids = message_ids[i : i + batch_size]
            try:
                fetch_res = await _execute_with_retry(
                    self.supabase_client.table("storage_memories")
                    .select("message_id,search_text")
                    .in_("message_id", batch_ids)
                    .is_("embedding", "null")
                    .execute,
                    "flush_embeddings:fetch",
                )
                rows: list[dict[str, Any]] = list(fetch_res.data or [])

                to_embed = [
                    (r["message_id"], r["search_text"])
                    for r in rows
                    if (r.get("search_text") or "").strip()
                ]
                if not to_embed:
                    continue

                id_list = [mid for mid, _ in to_embed]
                text_list = [text for _, text in to_embed]
                vectors = await embed_texts(text_list)

                for message_id, vec in zip(id_list, vectors):
                    pg_vec = cast_to_pgvector(vec)

                    await _execute_with_retry(
                        self.supabase_client.table("storage_memories")
                        .update({"embedding": pg_vec})
                        .eq("message_id", message_id)
                        .execute,
                        f"flush_embeddings:update:{message_id}",
                    )
            except Exception:
                logger.exception(
                    "supabase_memory: embedding flush failed for message_ids batch starting at %s",
                    i,
                )

    async def _index_session_incremental(
        self,
        session: Session,
        rows: list[dict[str, Any]],
        target: dict[str, str],
        all_ids: list[str],
    ) -> None:
        """Diff-based upsert: only insert/update/delete changed index rows."""
        to_remove = [mid for mid in all_ids if mid not in target]
        if to_remove:
            await _execute_with_retry(
                self.supabase_client.table("storage_memories")
                .delete()
                .in_("message_id", to_remove)
                .execute,
                "add_session_to_memory:delete_stale",
            )

        if not target:
            return

        existing_res = await _execute_with_retry(
            self.supabase_client.table("storage_memories")
            .select("message_id,search_text")
            .in_("message_id", list(target.keys()))
            .execute,
            "add_session_to_memory:select_existing",
        )
        existing = {
            r["message_id"]: r.get("search_text")
            for r in (existing_res.data or [])
            if r.get("message_id")
        }

        to_insert: list[dict[str, str]] = []
        to_update: list[str] = []
        for message_id, search_text in target.items():
            if message_id not in existing:
                to_insert.append({"message_id": message_id, "search_text": search_text})
            elif existing[message_id] != search_text:
                to_update.append(message_id)

        flush_ids: list[str] = []

        if to_insert:
            await _execute_with_retry(
                self.supabase_client.table("storage_memories")
                .insert(to_insert)
                .execute,
                "add_session_to_memory:insert",
            )
            flush_ids.extend(row["message_id"] for row in to_insert)

        for message_id in to_update:
            await _execute_with_retry(
                self.supabase_client.table("storage_memories")
                .update({"search_text": target[message_id], "embedding": None})
                .eq("message_id", message_id)
                .execute,
                f"add_session_to_memory:update:{message_id}",
            )
            flush_ids.append(message_id)

        if flush_ids:
            await self._flush_embeddings(flush_ids)

    async def _search_recent(
        self,
        *,
        app_name: str,
        user_id: str,
        limit: int,
    ) -> SearchMemoryResponse:
        """Return the most recent indexed messages (empty-query path, Core Brain parity)."""
        messages_res = await _execute_with_retry(
            self.supabase_client.table("storage_messages")
            .select("message_data, timestamp, storage_memories!inner(id)")
            .eq("app_name", app_name)
            .eq("user_email", user_id)
            .order("timestamp", desc=True)
            .limit(limit)
            .execute,
            "search_memory:recent",
        )

        response = SearchMemoryResponse()
        for row in messages_res.data or []:
            entry = _memory_entry_from_row(
                row.get("message_data") or {},
                row.get("timestamp"),
            )
            if entry is not None:
                response.memories.append(entry)
        return response

    async def _search_fts(
        self,
        *,
        app_name: str,
        user_id: str,
        query: str,
    ) -> SearchMemoryResponse:
        """Full-text search fallback when embeddings are disabled or unavailable."""
        rpc_res = await _execute_with_retry(
            self.supabase_client.rpc(
                "fts_match_storage_memories",
                memory_fts_rpc_params(
                    query,
                    app_name=app_name,
                    user_email=user_id,
                ),
            ).execute,
            "search_memory:fts",
        )

        response = SearchMemoryResponse()
        for row in rpc_res.data or []:
            entry = _memory_entry_from_row(
                row.get("message_data") or {},
                row.get("msg_timestamp"),
            )
            if entry is not None:
                response.memories.append(entry)
        return response

    async def _search_hybrid(
        self,
        *,
        app_name: str,
        user_id: str,
        query: str,
    ) -> SearchMemoryResponse:
        """Hybrid FTS + semantic search via RRF RPC."""
        vec = await embed_query(query)
        rpc_res = await _execute_with_retry(
            self.supabase_client.rpc(
                "hybrid_match_storage_memories",
                memory_hybrid_rpc_params(
                    query,
                    vec,
                    app_name=app_name,
                    user_email=user_id,
                ),
            ).execute,
            "search_memory:hybrid",
        )

        response = SearchMemoryResponse()
        for row in rpc_res.data or []:
            entry = _memory_entry_from_row(
                row.get("message_data") or {},
                row.get("msg_timestamp"),
            )
            if entry is not None:
                response.memories.append(entry)
        return response

    @override
    async def add_session_to_memory(self, session: Session) -> None:
        """Index qualifying session messages incrementally with fingerprint dedup."""
        key = self._session_key(session)
        async with self._get_save_lock(key):
            rows = await self._load_session_rows(session)
            if not rows:
                return

            target, _all_ids = _build_index_target(rows)
            fingerprint = _fingerprint_index(target)
            if self._last_saved_fingerprint.get(key) == fingerprint:
                return

            await self._index_session_incremental(session, rows, target, _all_ids)
            self._last_saved_fingerprint[key] = fingerprint

    @override
    async def search_memory(
        self,
        *,
        app_name: str,
        user_id: str,
        query: str,
    ) -> SearchMemoryResponse:
        """Search indexed messages: hybrid RRF when enabled, FTS-only otherwise."""
        if not query.strip():
            return await self._search_recent(
                app_name=app_name,
                user_id=user_id,
                limit=max(1, int(settings.ADK_MEMORY_SEARCH_LIMIT)),
            )

        if settings.ADK_MEMORY_EMBEDDING_ENABLED:
            try:
                return await self._search_hybrid(
                    app_name=app_name,
                    user_id=user_id,
                    query=query,
                )
            except Exception:
                logger.exception(
                    "supabase_memory: hybrid search failed; falling back to FTS"
                )

        return await self._search_fts(
            app_name=app_name,
            user_id=user_id,
            query=query,
        )
