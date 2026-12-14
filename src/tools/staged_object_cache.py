"""Local cache helpers for Slack-staged objects in Supabase Storage.

Shared by :mod:`src.tools.staged_file_reader` (text/CSV paging) and
:mod:`src.tools.staged_pdf_image_reader` (on-demand PDF image fetch).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)

_MAX_OBJECT_PATH_LENGTH = 512


def _validate_object_path(object_path: str) -> str | None:
    """Return None when *object_path* is valid, or an error string.

    Rejects empty strings, paths with ``..`` segments, and paths that start
    with ``/`` (which would escape the bucket namespace).
    """
    if not object_path or not object_path.strip():
        return "object_path must not be empty"

    stripped = object_path.strip()

    if len(stripped) > _MAX_OBJECT_PATH_LENGTH:
        return f"object_path exceeds maximum length of {_MAX_OBJECT_PATH_LENGTH}"

    if stripped.startswith("/"):
        return "object_path must not start with '/'"

    parts = re.split(r"[/\\]", stripped)
    if ".." in parts:
        return "object_path must not contain '..' components"

    return None  # valid


def _cache_path_for(object_path: str) -> Path:
    """Map *object_path* to a deterministic local cache file path.

    Uses SHA-256 of the object_path for a flat filename — no subdirectory
    nesting regardless of slashes in the key.
    """
    digest = hashlib.sha256(object_path.encode()).hexdigest()
    cache_dir = Path(settings.SLACK_UPLOAD_CACHE_DIR)
    return cache_dir / digest


def _ensure_cached(object_path: str) -> Path:
    """Return the local cache path for *object_path*, downloading if absent.

    The write is atomic (temp → rename) to prevent partial-read races.

    Raises:
        RuntimeError: on download failure or filesystem error.

    """
    cache_file = _cache_path_for(object_path)

    if cache_file.exists():
        logger.debug(
            "staged_file_cache_hit", object_path=object_path, cache_file=str(cache_file)
        )
        return cache_file

    logger.info("staged_file_cache_miss_downloading", object_path=object_path)

    from src.tools.slack_upload_storage import download_slack_file  # noqa: PLC0415

    try:
        raw_bytes = download_slack_file(object_path)
    except Exception as exc:
        raise RuntimeError(
            f"Failed to download staged file from Supabase Storage "
            f"(object_path={object_path!r}): {exc}"
        ) from exc

    cache_dir = cache_file.parent
    cache_dir.mkdir(parents=True, exist_ok=True)

    tmp_path = cache_file.with_suffix(".tmp")
    try:
        tmp_path.write_bytes(raw_bytes)
        tmp_path.rename(cache_file)
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Failed to write cache file for object_path={object_path!r}: {exc}"
        ) from exc

    logger.info(
        "staged_file_cached",
        object_path=object_path,
        cache_file=str(cache_file),
        size_bytes=len(raw_bytes),
    )
    return cache_file
