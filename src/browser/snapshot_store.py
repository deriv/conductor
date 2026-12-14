"""Per-session in-memory FAISS store for browser snapshot content.

Each ADK session gets its own isolated FAISS index.  Snapshots captured via
the browser tool's ``snapshot`` action are automatically indexed here so the
model can retrieve them with the configured **embedding model** without
reloading the page.  Retrieval uses **maximal marginal relevance (MMR)** over
embedding vectors (not plain similarity / ``semantic_search``-style ranking).

The embedded text for every document is:

    URL: <page_url>

    <snapshot_text>

Prepending the URL ensures that queries referencing the URL path or domain
(e.g. "checkout page", "example.com login") match on the URL portion while
queries referencing page structure (e.g. "submit button") match on the content.
"""

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from langchain_openai import OpenAIEmbeddings

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

# Module-level singleton so the store is shared across all tool calls inside
# the same process (ADK sessions are distinguished by session_id).
_store: Optional["SnapshotStore"] = None
_store_lock = asyncio.Lock()


@dataclass
class SnapshotEntry:
    """Metadata for a single indexed snapshot."""

    snapshot_id: str
    url: str
    title: str
    fmt: str
    timestamp: float
    text: str


@dataclass
class SnapshotStore:
    """In-memory FAISS store with per-session isolation.

    Each session identified by ``session_id`` gets its own ``FAISS`` index.
    Snapshots from different sessions never mix.
    """

    _embeddings: OpenAIEmbeddings = field(init=False)
    _indexes: dict[str, FAISS] = field(default_factory=dict, init=False)
    _entries: dict[str, dict[str, SnapshotEntry]] = field(
        default_factory=dict, init=False
    )

    def __post_init__(self) -> None:
        self._embeddings = OpenAIEmbeddings(
            model=settings.RAG_EMBEDDING_MODEL,
            openai_api_base=settings.OPENAI_BASE_URL or None,
            openai_api_key=settings.OPENAI_API_KEY or None,
            # OPENAI_BASE_URL points at a Cloudflare Access-protected LiteLLM
            # gateway; without these service-token headers every embedding call
            # is blocked with a CF 403 (see other OpenAIEmbeddings call sites,
            # e.g. core_brain/embedding.py).
            default_headers=settings.litellm_cloudflare_headers or None,
        )
        self._indexes = {}
        self._entries = {}

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _make_doc_text(self, url: str, text: str) -> str:
        """Combine URL and snapshot text into a single embeddable string."""
        if url:
            return f"URL: {url}\n\n{text}"
        return text

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def add_snapshot(
        self,
        session_id: str,
        text: str,
        url: str = "",
        title: str = "",
        fmt: str = "parsed",
    ) -> str:
        """Index a snapshot and return its unique snapshot_id.

        Args:
            session_id: ADK session identifier.  Use the same value when
                calling ``search`` to retrieve only this session's snapshots.
            text: Full snapshot text (accessibility tree or HTML body).
            url: Page URL at the time the snapshot was taken.
            title: Page title at the time the snapshot was taken.
            fmt: Snapshot format — ``"parsed"`` or ``"html_body"``.

        Returns:
            Opaque ``snapshot_id`` string that uniquely identifies this entry.

        """
        snapshot_id = str(uuid.uuid4())
        now = time.time()

        entry = SnapshotEntry(
            snapshot_id=snapshot_id,
            url=url,
            title=title,
            fmt=fmt,
            timestamp=now,
            text=text,
        )

        doc_text = self._make_doc_text(url, text)
        doc = Document(
            page_content=doc_text,
            metadata={
                "snapshot_id": snapshot_id,
                "url": url,
                "title": title,
                "format": fmt,
                "timestamp": now,
                "session_id": session_id,
            },
        )

        if session_id not in self._indexes:
            self._indexes[session_id] = FAISS.from_documents([doc], self._embeddings)
        else:
            self._indexes[session_id].add_documents([doc])

        if session_id not in self._entries:
            self._entries[session_id] = {}
        self._entries[session_id][snapshot_id] = entry

        logger.info(
            "snapshot_indexed",
            session_id=session_id,
            snapshot_id=snapshot_id,
            url=url,
            fmt=fmt,
            text_len=len(text),
        )
        return snapshot_id

    def search(
        self,
        session_id: str,
        query: str,
        k: int = 5,
    ) -> list[dict]:
        """Search snapshots using the embedding model + MMR (not similarity-only retrieval).

        Args:
            session_id: ADK session identifier to scope the search.
            query: Natural-language query (e.g. ``"login form email input"``).
            k: Maximum number of results to return.

        Returns:
            List of result dicts (MMR order), each with keys:
            ``snapshot_id``, ``url``, ``title``, ``format``, ``timestamp``,
            ``text``, ``mmr_rank`` (1 = highest priority in the MMR set).
            Returns an empty list when no snapshots are indexed for the session.

        """
        if session_id not in self._indexes:
            return []

        index = self._indexes[session_id]
        fetch_k = max(20, k * 5)
        try:
            docs = index.max_marginal_relevance_search(
                query,
                k=k,
                fetch_k=fetch_k,
                lambda_mult=0.55,
            )
        except Exception as exc:
            logger.warning(
                "snapshot_search_failed", session_id=session_id, error=str(exc)
            )
            return []

        results = []
        for rank, doc in enumerate(docs, start=1):
            sid = doc.metadata.get("snapshot_id", "")
            entry = self._entries.get(session_id, {}).get(sid)
            results.append(
                {
                    "snapshot_id": sid,
                    "url": doc.metadata.get("url", ""),
                    "title": doc.metadata.get("title", ""),
                    "format": doc.metadata.get("format", "parsed"),
                    "timestamp": doc.metadata.get("timestamp", 0.0),
                    "text": entry.text if entry else "",
                    "mmr_rank": rank,
                }
            )

        return results

    def session_count(self, session_id: str) -> int:
        """Return how many snapshots have been indexed for a session."""
        return len(self._entries.get(session_id, {}))

    def clear_session(self, session_id: str) -> None:
        """Remove all snapshots for a session (e.g. on session teardown)."""
        self._indexes.pop(session_id, None)
        self._entries.pop(session_id, None)
        logger.info("snapshot_session_cleared", session_id=session_id)


def get_snapshot_store() -> SnapshotStore:
    """Return the process-level singleton SnapshotStore.

    The store is created lazily on first access.  It is intentionally a
    module-level singleton so every browser tool call within the same
    process shares the same indexed snapshots.
    """
    global _store  # noqa: PLW0603
    if _store is None:
        _store = SnapshotStore()
    return _store
