"""Supabase Storage helpers for staging large Slack-uploaded files.

Both the Slack bot (upload side) and the ADK server (download/cache side) import
this module.  It mirrors the pattern in ``discovery_agent/tools/github.py`` but
uses a **private** bucket so that uploaded CSVs/text files are never publicly
accessible.

Uses the project-wide ``CORE_AUTOMATION_SUPABASE_URL`` / ``CORE_AUTOMATION_SUPABASE_API_KEY``
credentials (same Supabase project as conversation history / KB tools; see
``src/tools/agent_html_storage.py`` for the same pattern) rather than the
main-project ``SUPABASE_URL`` / ``SUPABASE_API_KEY`` pair.
"""

import re
import threading
import uuid
from typing import Any

from src.config.settings import settings
from src.logging import get_logger
from supabase import create_client

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Module-level Supabase client cache
# ---------------------------------------------------------------------------
# Keyed by (supabase_url, supabase_key) so different credential sets each get
# their own client, and a pod restart (new process) starts fresh automatically.
_client_cache: dict[tuple[str, str], Any] = {}
_client_cache_lock = threading.Lock()

# Tracks (supabase_url, bucket) pairs that have already been verified to exist,
# so _ensure_private_bucket's list_buckets() round-trip is skipped after the
# first successful check.
_bucket_verified: set[tuple[str, str]] = set()


def _get_or_create_client(supabase_url: str, supabase_key: str) -> Any:  # noqa: ANN401
    """Return a cached Supabase client for *supabase_url* / *supabase_key*.

    Creates a new client on first call for a given credential pair and reuses
    it on every subsequent call, avoiding per-request HTTP session allocation.
    Thread-safe: a ``threading.Lock`` prevents duplicate construction under
    concurrent callers.
    """
    cache_key = (supabase_url, supabase_key)
    with _client_cache_lock:
        if cache_key not in _client_cache:
            _client_cache[cache_key] = create_client(supabase_url, supabase_key)
        return _client_cache[cache_key]


def _ensure_private_bucket(client: Any, bucket: str) -> None:  # noqa: ANN401
    """Create *bucket* as a private Supabase Storage bucket if it does not exist.

    Silently succeeds when the bucket already exists. Any unexpected error is
    re-raised so the caller can surface it to the user.
    """
    try:
        existing = {b.name for b in client.storage.list_buckets()}
        if bucket not in existing:
            logger.info(
                "slack_upload_bucket_not_found_creating_private_bucket", bucket=bucket
            )
            client.storage.create_bucket(bucket, options={"public": False})
            logger.info("slack_upload_private_bucket_created", bucket=bucket)
    except Exception as exc:
        # If listing or creation fails (e.g. already exists race), attempt to
        # continue — the upload call will surface a meaningful error if needed.
        logger.warning("slack_upload_bucket_ensure_error", bucket=bucket, error=exc)


def _is_bucket_not_found(exc: Exception) -> bool:
    """Return True if *exc* looks like a Supabase "bucket does not exist" error.

    Distinguishes a missing bucket (safe to auto-create and retry) from other
    failures like an invalid/expired API key, which retrying would not fix.
    """
    status = str(getattr(exc, "status", "")).lower()
    code = str(getattr(exc, "code", "")).lower()
    message = str(getattr(exc, "message", "") or exc).lower()
    looks_like_missing_bucket = (
        "bucket" in message and "not" in message and "found" in message
    )
    return looks_like_missing_bucket or (status == "404" and "bucket" in code)


def _safe_filename(filename: str) -> str:
    """Strip path components and replace non-alphanumeric characters.

    Returns a filename that is safe to use as part of a Supabase Storage
    object key — no directory traversal, no whitespace, no special characters
    beyond ``-`` and ``_``.
    """
    basename = filename.replace("\\", "/").split("/")[-1]
    # Replace anything that is not alphanumeric, dot, dash, or underscore.
    safe = re.sub(r"[^\w.\-]", "_", basename)
    # Collapse consecutive underscores/dashes for readability.
    safe = re.sub(r"[_\-]{2,}", "_", safe)
    return safe or "upload"


def make_object_path(thread_ts: str, filename: str) -> str:
    """Construct a thread-scoped, collision-free object key.

    Format: ``<thread_ts>/<uuid_hex>_<safe_filename>``

    The ``thread_ts`` is the Slack thread timestamp, which is already URL-safe
    and scopes the object to the conversation.  A UUID prefix ensures no
    collision even if the same filename is uploaded twice in the same thread.
    """
    safe_ts = re.sub(r"[^\w.\-]", "_", thread_ts) if thread_ts else "unknown"
    safe_name = _safe_filename(filename)
    unique_prefix = uuid.uuid4().hex[:12]
    return f"{safe_ts}/{unique_prefix}_{safe_name}"


def upload_slack_file(*, object_path: str, data: bytes, content_type: str) -> str:
    """Upload *data* to the private ``SLACK_UPLOAD_BUCKET`` at *object_path*.

    Args:
        object_path:  Supabase Storage object key (from :func:`make_object_path`).
        data:         Raw file bytes.
        content_type: MIME type string (e.g. ``"text/csv"``).

    Returns:
        The *object_path* on success (opaque key for later download).

    Raises:
        Exception: Any Supabase Storage error is re-raised.

    """
    # ponytail: K8s secrets/env files are prone to picking up a trailing
    # newline or space, which silently turns a valid service-role JWT into
    # one that Supabase rejects as "Invalid Compact JWS". Stripping here is
    # cheap insurance against that specific class of misconfiguration.
    supabase_url = (settings.CORE_AUTOMATION_SUPABASE_URL or "").strip()
    supabase_key = (settings.CORE_AUTOMATION_SUPABASE_API_KEY or "").strip()
    bucket = settings.SLACK_UPLOAD_BUCKET

    if not supabase_url or not supabase_key:
        raise RuntimeError(
            "CORE_AUTOMATION_SUPABASE_URL and CORE_AUTOMATION_SUPABASE_API_KEY "
            "must be set to stage large Slack files."
        )

    client = _get_or_create_client(supabase_url, supabase_key)

    bucket_key = (supabase_url, bucket)
    if bucket_key not in _bucket_verified:
        _ensure_private_bucket(client, bucket)
        _bucket_verified.add(bucket_key)

    upload_kwargs = {
        "path": object_path,
        "file": data,
        "file_options": {"content-type": content_type or "application/octet-stream"},
    }
    try:
        client.storage.from_(bucket).upload(**upload_kwargs)
    except Exception as exc:
        # The proactive _ensure_private_bucket check above can miss a bucket
        # that was deleted/never created after the first verification was
        # cached (or on a cold cache with a stale successful check). If the
        # upload itself reports the bucket is missing, create it and retry
        # once; any other error (e.g. an invalid API key) is re-raised as-is.
        if not _is_bucket_not_found(exc):
            raise
        logger.info(
            "slack_upload_bucket_missing_on_upload_retrying", bucket=bucket, error=exc
        )
        client.storage.create_bucket(bucket, options={"public": False})
        _bucket_verified.add(bucket_key)
        client.storage.from_(bucket).upload(**upload_kwargs)

    logger.info(
        "slack_file_staged_to_supabase_storage",
        bucket=bucket,
        object_path=object_path,
        size_bytes=len(data),
    )
    return object_path


def download_slack_file(object_path: str) -> bytes:
    """Download *object_path* from the private ``SLACK_UPLOAD_BUCKET``.

    Uses the project-wide service key (``CORE_AUTOMATION_SUPABASE_API_KEY``)
    so no public URL is ever minted.

    Args:
        object_path: Supabase Storage object key returned by
                     :func:`upload_slack_file` / :func:`make_object_path`.

    Returns:
        Raw file bytes.

    Raises:
        Exception: Any Supabase Storage download error is re-raised.

    """
    supabase_url = (settings.CORE_AUTOMATION_SUPABASE_URL or "").strip()
    supabase_key = (settings.CORE_AUTOMATION_SUPABASE_API_KEY or "").strip()
    bucket = settings.SLACK_UPLOAD_BUCKET

    if not supabase_url or not supabase_key:
        raise RuntimeError(
            "CORE_AUTOMATION_SUPABASE_URL and CORE_AUTOMATION_SUPABASE_API_KEY "
            "must be set to read staged Slack files."
        )

    client = _get_or_create_client(supabase_url, supabase_key)
    raw: bytes = client.storage.from_(bucket).download(object_path)

    logger.info(
        "slack_file_downloaded_from_supabase_storage",
        bucket=bucket,
        object_path=object_path,
        size_bytes=len(raw),
    )
    return raw
