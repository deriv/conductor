"""On-demand PDF image reader for images staged from Slack PDF uploads.

When a Slack-uploaded PDF has more images than ``SLACK_PDF_MAX_IMAGES``, the
Slack ingress stages every extracted image in Supabase Storage and injects a
manifest listing ``object_path`` keys.  Agents call this tool to fetch one
image at a time; the bytes are saved as an ADK artifact so the shared
``load_artifact_references`` before_model_callback can inject them as a real
vision part on the next model turn.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from google.adk.tools.tool_context import ToolContext
from google.genai import types

from src.logging import get_logger
from src.tools.executor_client import run_sync
from src.tools.staged_object_cache import _ensure_cached, _validate_object_path

logger = get_logger(__name__)

_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _mime_from_object_path(object_path: str) -> str:
    basename = object_path.strip().split("/")[-1].lower()
    for ext, mime in _MIME_BY_EXT.items():
        if basename.endswith(ext):
            return mime
    return "image/png"


def get_pdf_image(
    object_path: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    """Fetch one image extracted from a staged PDF so the model can view it.

    Downloads the image from the private ``slack-uploads`` Supabase Storage
    bucket (cached locally after the first call), saves it as an ADK artifact,
    and returns an ``Artifact ID`` / ``Filename`` marker that the shared
    ``load_artifact_references`` callback injects as a vision part.

    Args:
        object_path: Supabase Storage object key from the ``[PDF Images: ...]``
            context part injected into the conversation.
        tool_context: ADK tool context (injected automatically) used to save
            the artifact.

    Returns:
        A dict with ``result`` (success marker text) or ``error``.

    """
    path_error = _validate_object_path(object_path)
    if path_error:
        return {"error": path_error, "result": ""}

    try:
        cache_file = _ensure_cached(object_path)
    except RuntimeError as exc:
        logger.error(
            "get_pdf_image_download_failed", object_path=object_path, error=str(exc)
        )
        return {"error": str(exc), "result": ""}

    try:
        image_bytes = cache_file.read_bytes()
    except Exception as exc:
        return {"error": f"Failed to read cached image: {exc}", "result": ""}

    if not image_bytes:
        return {"error": "Staged image is empty", "result": ""}

    mime_type = _mime_from_object_path(object_path)
    extension_map = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/gif": ".gif",
        "image/webp": ".webp",
    }
    extension = extension_map.get(mime_type, ".png")
    timestamp = int(time.time() * 1000)
    unique_id = uuid.uuid4().hex[:8]
    filename = f"pdf_image_{timestamp}_{unique_id}{extension}"

    artifact_part = types.Part(
        inline_data=types.Blob(mime_type=mime_type, data=image_bytes)
    )

    try:
        artifact_id = run_sync(
            tool_context.save_artifact(
                filename=filename,
                artifact=artifact_part,
                custom_metadata={
                    "action": "get_pdf_image",
                    "object_path": object_path,
                    "size_bytes": len(image_bytes),
                    "mime_type": mime_type,
                },
            )
        )
    except Exception as exc:
        logger.error(
            "get_pdf_image_save_artifact_failed",
            object_path=object_path,
            error=str(exc),
        )
        return {"error": f"Failed to save image artifact: {exc}", "result": ""}

    logger.info(
        "get_pdf_image_loaded",
        object_path=object_path,
        artifact_id=artifact_id,
        filename=filename,
        size_bytes=len(image_bytes),
    )
    return {
        "error": None,
        "result": (f"Image loaded.\nArtifact ID: {artifact_id}\nFilename: {filename}"),
    }
