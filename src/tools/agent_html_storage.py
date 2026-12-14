"""Supabase Storage helpers for agent-authored canvases.

The ``design_and_publish_html`` tool (see ``src.tools.html_designer``) uploads
an HTML page into a private ``agent-html`` bucket keyed by session id via
``store_html_document``.
"""

import re
import threading
import uuid
from typing import Any

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

# 5 MB is plenty for an explanation page; guards against runaway generation.
_MAX_HTML_BYTES = 5 * 1024 * 1024

# ---------------------------------------------------------------------------
# Module-level Supabase client cache (same pattern as slack_upload_storage.py)
# ---------------------------------------------------------------------------
_client_cache: dict[tuple[str, str], Any] = {}
_client_cache_lock = threading.Lock()
_bucket_verified: set[tuple[str, str]] = set()


def _get_or_create_client(supabase_url: str, supabase_key: str) -> Any:  # noqa: ANN401
    """Return a cached Supabase client keyed by (url, key)."""
    cache_key = (supabase_url, supabase_key)
    with _client_cache_lock:
        if cache_key not in _client_cache:
            from supabase import create_client  # noqa: PLC0415

            _client_cache[cache_key] = create_client(supabase_url, supabase_key)
        return _client_cache[cache_key]


def _ensure_private_bucket(client: Any, bucket: str) -> None:  # noqa: ANN401
    """Create *bucket* as a private bucket if it does not already exist."""
    try:
        existing = {b.name for b in client.storage.list_buckets()}
        if bucket not in existing:
            logger.info("agent_html_bucket_not_found_creating", bucket=bucket)
            client.storage.create_bucket(bucket, options={"public": False})
            logger.info("agent_html_bucket_created", bucket=bucket)
    except Exception as exc:
        # Swallow; the upload call will surface a meaningful error if needed.
        logger.warning("agent_html_bucket_ensure_error", bucket=bucket, error=exc)


def _safe_slug(title: str) -> str:
    """Derive a URL-safe filename slug from *title* (≤40 chars)."""
    slug = re.sub(r"[^\w.\-]", "_", title.strip())
    slug = re.sub(r"[_\-]{2,}", "_", slug)
    return (slug or "page")[:40]


def upload_agent_html(*, object_path: str, html: str) -> str:
    """Upload *html* to the private agent-html bucket at *object_path*.

    Uses the CORE_AUTOMATION Supabase project. The bucket stays private.

    Args:
        object_path: Storage key, e.g. ``{session_id}/{uuid}_{slug}.html``.
        html:        Full HTML document string.

    Returns:
        *object_path* on success.

    Raises:
        RuntimeError: If required env vars are missing.
        Exception:    Any Supabase Storage error.

    """
    supabase_url = settings.CORE_AUTOMATION_SUPABASE_URL
    supabase_key = settings.CORE_AUTOMATION_SUPABASE_API_KEY
    bucket = settings.AGENT_HTML_BUCKET

    if not supabase_url or not supabase_key:
        raise RuntimeError(
            "CORE_AUTOMATION_SUPABASE_URL and CORE_AUTOMATION_SUPABASE_API_KEY "
            "must be set to upload agent canvases."
        )

    client = _get_or_create_client(supabase_url, supabase_key)

    bucket_key = (supabase_url, bucket)
    if bucket_key not in _bucket_verified:
        _ensure_private_bucket(client, bucket)
        _bucket_verified.add(bucket_key)

    html_bytes = html.encode("utf-8")
    client.storage.from_(bucket).upload(
        path=object_path,
        file=html_bytes,
        file_options={"content-type": "text/html; charset=utf-8"},
    )

    logger.info(
        "agent_html_uploaded",
        bucket=bucket,
        object_path=object_path,
        size_bytes=len(html_bytes),
    )
    return object_path


# ---------------------------------------------------------------------------
# Session-keyed storage (used by the design_and_publish_html tool)
# ---------------------------------------------------------------------------


def resolve_session_id(tool_context: Any) -> str:  # noqa: ANN401
    """Return the ADK session id for *tool_context*.

    Falls back to ``invocation_id`` then ``"unknown"`` so a missing session
    never crashes the upload.  Must run in the *parent* agent's tool context so
    canvases are keyed by the real conversation id (an ``AgentTool`` sub-agent
    runs under an ephemeral in-memory session and would key them wrong).
    """
    invocation_ctx = getattr(tool_context, "_invocation_context", None)
    session = getattr(invocation_ctx, "session", None)
    return getattr(session, "id", None) or getattr(
        tool_context, "invocation_id", "unknown"
    )


def resolve_user_email(tool_context: Any) -> str | None:  # noqa: ANN401
    """Return the requesting user's email from the session state, or None.

    The Slack event handler stores ``auth_context`` (with ``user_email``) in
    the ADK session state before the agent runs.  ``tool_context.state`` is the
    same state object, so we can read it directly here.
    """
    try:
        state = getattr(tool_context, "state", None)
        auth_ctx = state.get("auth_context") if state is not None else None
        if isinstance(auth_ctx, dict):
            email = auth_ctx.get("user_email")
            return email if isinstance(email, str) and email else None
    except Exception:  # noqa: BLE001
        logger.debug("Could not read user_email from tool_context state", exc_info=True)
    return None


def _record_artifact_metadata(
    client: Any,  # noqa: ANN401
    *,
    session_id: str,
    storage_path: str,
    filename: str,
    title: str,
    created_by: str | None,
) -> None:
    """Insert a row into ``agent_html_artifacts`` — best-effort, never raises."""
    try:
        client.table("agent_html_artifacts").insert(
            {
                "session_id": session_id,
                "storage_path": storage_path,
                "filename": filename,
                "title": title,
                "created_by": created_by,
            }
        ).execute()
    except Exception as exc:
        logger.warning(
            "agent_html_artifact_metadata_insert_failed",
            storage_path=storage_path,
            error=exc,
        )


def store_html_document(*, html: str, title: str, tool_context: Any) -> dict:  # noqa: ANN401
    """Validate *html* and upload it under the current session.

    Returns a dict with ``success`` and either ``object_path`` (on success) or
    ``error`` (on failure).
    """
    if not isinstance(html, str) or not html.strip():
        return {"success": False, "error": "html must be a non-empty string"}

    html_bytes = html.encode("utf-8")
    if len(html_bytes) > _MAX_HTML_BYTES:
        return {
            "success": False,
            "error": f"html is too large ({len(html_bytes):,} bytes; limit {_MAX_HTML_BYTES:,})",
        }

    if not isinstance(title, str) or not title.strip():
        title = "agent-page"

    session_id = resolve_session_id(tool_context)
    user_email = resolve_user_email(tool_context)
    filename = f"{uuid.uuid4().hex[:12]}_{_safe_slug(title)}.html"
    object_path = f"{session_id}/{filename}"

    try:
        upload_agent_html(object_path=object_path, html=html)
    except Exception as exc:
        logger.error("agent_html_upload_failed", object_path=object_path, error=exc)
        return {"success": False, "error": str(exc)}

    supabase_url = settings.CORE_AUTOMATION_SUPABASE_URL
    supabase_key = settings.CORE_AUTOMATION_SUPABASE_API_KEY
    client = _get_or_create_client(supabase_url, supabase_key)
    _record_artifact_metadata(
        client,
        session_id=session_id,
        storage_path=object_path,
        filename=filename,
        title=title,
        created_by=user_email,
    )

    result: dict[str, Any] = {"success": True, "object_path": object_path}
    base_url = (settings.DASHBOARD_URL or "").strip().rstrip("/")
    if base_url:
        result["url"] = f"{base_url}/canvases/{object_path}"
    return result
