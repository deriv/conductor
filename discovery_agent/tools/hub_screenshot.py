"""Capture a TestMu Appium hub screenshot onto the ADK server disk.

Used by ``mobile_tool`` ``action=screenshot``. Must run on conductor-server so
Slack, GitHub filing, and vision can read ``BROWSER_MEDIA_PATH``.
"""

from __future__ import annotations

import base64
import re
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from src.browser.adaptive_compression import adaptive_compress
from src.browser.browser_tool import save_media_buffer
from src.browser.image_compression import ImageCompressionError
from src.config.settings import settings
from src.logging import get_logger
from src.tools.executor_client import run_sync
from src.utils.signed_url import sign_media_url

logger = get_logger(__name__)

_HUB = "https://mobile-hub.lambdatest.com/wd/hub"
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_HTTP_TIMEOUT_SECONDS = 60.0
_MEDIA_CATEGORY = "hub"


def _compress_hub_image(png: bytes) -> tuple[bytes, str]:
    """Downscale + JPEG the same way ``browser_tool`` screenshots do."""
    context_limit = settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_CONTEXT_TOKENS
    try:
        compressed, mime_type, _tier = adaptive_compress(
            png,
            context_remaining=context_limit,
            context_limit=context_limit,
            screenshot_count=0,
        )
        return compressed, mime_type
    except ImageCompressionError:
        return png, "image/png"


def _persist_hub_image(image_bytes: bytes, mime_type: str) -> tuple[str, str]:
    """Write under BROWSER_MEDIA_PATH/hub/. Returns (disk_path, media_url)."""
    saved = save_media_buffer(
        buffer=image_bytes,
        mime_type=mime_type,
        category=_MEDIA_CATEGORY,
        size=len(image_bytes),
    )
    disk_path = saved["path"]
    rel = Path(disk_path).relative_to(settings.BROWSER_MEDIA_PATH)
    raw_path = f"/browser-media/{rel.as_posix()}"
    try:
        return disk_path, sign_media_url(raw_path)
    except Exception:  # noqa: BLE001
        return disk_path, raw_path


def _decode_hub_png(response: httpx.Response) -> bytes | dict[str, str]:
    """Turn a hub screenshot HTTP body into PNG/JPEG bytes.

    Appium wraps base64 at 76 cols; ``validate=True`` rejects those newlines.
    """
    headers = getattr(response, "headers", None)
    raw_ct = headers.get("content-type") if headers is not None else None
    content_type = raw_ct.lower() if isinstance(raw_ct, str) else ""
    body = getattr(response, "content", None)
    raw = bytes(body) if isinstance(body, bytes | bytearray) else b""
    if "image/" in content_type and (
        raw.startswith(b"\x89PNG") or raw.startswith(b"\xff\xd8")
    ):
        return raw
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001
        payload = None
    b64: str | None = None
    if isinstance(payload, str):
        b64 = payload
    elif isinstance(payload, dict):
        value = payload.get("value")
        if isinstance(value, str):
            b64 = value
        elif isinstance(value, dict):
            inner = value.get("screenshot") or value.get("value")
            if isinstance(inner, str):
                b64 = inner
            elif value.get("error"):
                return {
                    "error": "hub_error",
                    "message": str(value.get("message") or value.get("error"))[:300],
                }
    if not b64:
        return {
            "error": "empty_screenshot",
            "message": "Hub screenshot returned no image data.",
        }
    if b64.startswith("data:") and "," in b64:
        b64 = b64.split(",", 1)[1]
    try:
        return base64.b64decode(b64)
    except Exception as exc:  # noqa: BLE001
        logger.warning("hub_screenshot_decode_failed", error=str(exc))
        return {
            "error": "decode_failed",
            "message": "Hub screenshot could not be decoded.",
        }


def hub_screenshot(
    session_id: str,
    tool_context: ToolContext,
    *,
    post_to_slack: bool = True,
) -> dict[str, Any]:
    """Fetch the current Appium hub screenshot onto the ADK server.

    Do not ``GET /screenshot`` via ``run_command`` — that writes on the
    code-executor and Slack/GitHub cannot read those files.

    Args:
        session_id: TestMu Appium session id from ``POST /session``.
        tool_context: ADK tool context (injected).
        post_to_slack: When True, attach ``_slack_screenshot_url`` so Slack
            uploads the image. Disk persist + artifact still happen either way.

    """
    sid = (session_id or "").strip()
    if not _SESSION_ID_RE.fullmatch(sid):
        return {
            "error": "invalid_session_id",
            "message": "session_id must be 8–128 letters, digits, underscores, or hyphens.",
        }
    if not settings.testmu_enabled:
        return {
            "error": "testmu_not_configured",
            "message": "TestMu credentials (TESTMU_USERNAME / TESTMU_ACCESS_KEY) are not configured.",
        }

    url = f"{_HUB}/session/{sid}/screenshot"
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT_SECONDS) as client:
            response = client.get(
                url,
                auth=(
                    settings.TESTMU_USERNAME,
                    settings.TESTMU_ACCESS_KEY,
                ),
            )
    except httpx.TimeoutException:
        return {
            "error": "timeout",
            "message": f"Hub screenshot timed out after {_HTTP_TIMEOUT_SECONDS:.0f}s.",
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("hub_screenshot_request_failed", error=str(exc))
        return {"error": "request_failed", "message": "Hub screenshot request failed."}

    if response.status_code == 404:
        return {
            "error": "session_dead",
            "message": "session dead (404) — start a new one",
        }
    if response.status_code >= 400:
        logger.warning(
            "hub_screenshot_http_error",
            status=response.status_code,
        )
        return {
            "error": "http_error",
            "message": f"Hub screenshot failed (HTTP {response.status_code}).",
        }

    png = _decode_hub_png(response)
    if isinstance(png, dict):
        return png

    image_bytes, mime_type = _compress_hub_image(png)
    if len(image_bytes) > settings.MOBILE_TOOL_SCREENSHOT_MAX_BYTES:
        return {
            "error": "too_large",
            "message": "Hub screenshot exceeded the configured size limit.",
        }

    ext = ".jpg" if mime_type in ("image/jpeg", "image/jpg") else ".png"
    filename = f"hub_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}{ext}"
    artifact_id: Any = None
    try:
        artifact_id = run_sync(
            tool_context.save_artifact(
                filename=filename,
                artifact=types.Part(
                    inline_data=types.Blob(mime_type=mime_type, data=image_bytes)
                ),
                custom_metadata={
                    "action": "hub_screenshot",
                    "size_bytes": len(image_bytes),
                    "mime_type": mime_type,
                },
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("hub_screenshot_save_artifact_failed", error=str(exc))

    saved_path: str | None = None
    screenshot_url: str | None = None
    try:
        saved_path, screenshot_url = _persist_hub_image(image_bytes, mime_type)
    except Exception as exc:  # noqa: BLE001
        logger.warning("hub_screenshot_media_persist_failed", error=str(exc))

    if saved_path is None and artifact_id is None:
        return {
            "error": "persist_failed",
            "message": "Hub screenshot could not be persisted.",
        }

    artifact_line = f"Artifact ID: {artifact_id}\n" if artifact_id is not None else ""
    filename_line = f"Filename: {filename}\n" if artifact_id is not None else ""
    saved_line = f"Saved to: {saved_path}\n" if saved_path else ""
    result: dict[str, Any] = {
        "result": (
            "Screenshot captured and saved as artifact.\n"
            f"{artifact_line}"
            f"{filename_line}"
            f"{saved_line}"
        ).rstrip()
        + "\n",
    }
    if post_to_slack and screenshot_url:
        result["_slack_screenshot_url"] = screenshot_url
        result["_slack_screenshot_description"] = "hub screenshot"
    return result
