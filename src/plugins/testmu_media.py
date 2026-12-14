"""Persist TestMu MCP screenshots to disk so they can reach Slack.

TestMu's MCP tools (``fetchAutomationScreenshots``, ``takeAppScreenshot``)
return images that live in TestMu's cloud — either as inline base64
blocks or as ``https://`` URLs. Every Slack image-delivery rail in Conductor
(the cron runner's screenshot upload, the interactive Slack event handler,
and the ``slack_send_message``/``post_file_to_slack`` tools) only knows how
to read bytes already sitting on the ADK server's disk under
``settings.BROWSER_MEDIA_PATH``.

This plugin bridges that gap: it intercepts TestMu screenshot tool
results, downloads/decodes each image, writes it under
``BROWSER_MEDIA_PATH/testmu/`` via the same helper the browser and
Android tools use, and rewrites the tool result so:

* the raw base64 bytes never enter the model's context (they are replaced
  by short "Saved to: <path>" text lines) — a single screenshot response can
  otherwise carry several hundred KB of base64 per image;
* the first persisted screenshot is advertised via ``_slack_screenshot_url``
  / ``_slack_screenshot_description``, which the cron runner and the Slack
  event handler already auto-upload with no further wiring;
* every persisted screenshot gets a ``Saved to: /browser-media/...`` (or
  absolute path) line the agent can pass straight into
  ``slack_send_message(file_paths=...)``.

Failures are always non-fatal: on any error this plugin returns ``None`` so
the original TestMu tool result is used unmodified.
"""

from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.browser.browser_tool import save_media_buffer
from src.config.settings import settings
from src.logging import get_logger
from src.utils.signed_url import sign_media_url

logger = get_logger(__name__)

_MEDIA_CATEGORY = "testmu"

_SCREENSHOT_TOOL_NAMES = frozenset(
    {
        "testmu_getSmartUIScreenshotInfo",
        "testmu_getSmartUIResources",
        "testmu_analyzeSmartUIRun",
        "testmu_getAccessibilityReport",
        "testmu_takeAppScreenshot",
        "testmu_fetchAutomationScreenshots",
        "testmu_fetchRCA",
        "testmu_getFailureLogs",
    }
)

_EXTENSION_BY_MIME = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/webp": "webp",
}

_IMAGE_URL_RE = re.compile(
    r"https?://\S+?\.(?:png|jpe?g|webp)(?:\?\S*)?", re.IGNORECASE
)


def _is_testmu_host(url: str) -> bool:
    host = urlparse(url).hostname or ""
    return host.endswith("lambdatest.com") or host.endswith("testmuai.com")


class TestMuMediaPlugin(BasePlugin):
    """After-tool-callback plugin that persists TestMu screenshots to disk."""

    def __init__(self) -> None:
        super().__init__(name="testmu_media")

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],  # noqa: ARG002
        tool_context: ToolContext,  # noqa: ARG002
        result: dict,
    ) -> dict | None:
        if tool.name not in _SCREENSHOT_TOOL_NAMES:
            return None
        if not isinstance(result, dict):
            return None

        content = result.get("content")
        if not isinstance(content, list) or not content:
            return None

        try:
            return await self._rewrite_result(result, content)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "testmu_media_rewrite_failed",
                tool_name=tool.name,
                error=str(exc),
            )
            return None

    async def _rewrite_result(self, result: dict, content: list[Any]) -> dict | None:
        """Return a rewritten result dict, or ``None`` when nothing to persist."""
        configured_max = settings.TESTMU_SLACK_MAX_SCREENSHOTS
        if configured_max == 0:
            return None
        max_screenshots = None if configured_max is None else max(0, configured_max)

        new_content: list[Any] = []
        persisted: list[
            tuple[str, str, str]
        ] = []  # (disk_path, media_url, description)
        skipped = 0

        for block in content:
            if not isinstance(block, dict):
                new_content.append(block)
                continue

            block_type = block.get("type")

            if block_type == "image" and isinstance(block.get("data"), str):
                if max_screenshots is not None and len(persisted) >= max_screenshots:
                    skipped += 1
                    continue
                saved = await self._persist_base64_image(block)
                if saved is None:
                    new_content.append(block)
                    continue
                persisted.append(saved)
                new_content.append({"type": "text", "text": f"Saved to: {saved[0]}"})
                continue

            if block_type == "text" and isinstance(block.get("text"), str):
                new_content.append(block)
                urls = _IMAGE_URL_RE.findall(block["text"])
                if max_screenshots is not None:
                    remaining = max_screenshots - len(persisted)
                    if remaining <= 0:
                        skipped += len(urls)
                        continue
                    urls = urls[:remaining]
                for url in urls:
                    saved = await self._persist_image_url(url)
                    if saved is None:
                        continue
                    persisted.append(saved)
                    new_content.append(
                        {"type": "text", "text": f"Saved to: {saved[0]}"}
                    )
                continue

            new_content.append(block)

        if not persisted:
            return None

        if skipped:
            new_content.append(
                {
                    "type": "text",
                    "text": (
                        f"{skipped} additional screenshot(s) were not persisted "
                        f"(cap of {max_screenshots} per call reached)."
                    ),
                }
            )

        rewritten = dict(result)
        rewritten["content"] = new_content

        first_path, first_url, first_description = persisted[0]
        rewritten["_slack_screenshot_url"] = first_url
        rewritten["_slack_screenshot_description"] = first_description

        logger.info(
            "testmu_media_persisted_screenshots",
            count=len(persisted),
            skipped=skipped,
        )
        return rewritten

    async def _persist_base64_image(
        self, block: dict[str, Any]
    ) -> tuple[str, str, str] | None:
        mime_type = block.get("mimeType") or block.get("mimetype") or "image/png"
        try:
            image_bytes = base64.b64decode(block["data"], validate=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("testmu_media_base64_decode_failed", error=str(exc))
            return None
        if len(image_bytes) > settings.TESTMU_SCREENSHOT_MAX_BYTES:
            logger.warning(
                "testmu_media_image_too_large",
                size=len(image_bytes),
                limit=settings.TESTMU_SCREENSHOT_MAX_BYTES,
            )
            return None
        return await self._save_and_sign(image_bytes, mime_type, "TestMu screenshot")

    async def _persist_image_url(self, url: str) -> tuple[str, str, str] | None:
        # TestMu's own screenshot/log URLs require the account's Basic
        # auth credentials; third-party CDN URLs (e.g. Percy) generally don't.
        auth = None
        if _is_testmu_host(url) and settings.testmu_mcp_enabled:
            auth = (settings.testmu_username, settings.testmu_access_key)

        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.get(url, auth=auth)
                response.raise_for_status()
                image_bytes = response.content
        except Exception as exc:  # noqa: BLE001
            logger.warning("testmu_media_url_download_failed", url=url, error=str(exc))
            return None

        if len(image_bytes) > settings.TESTMU_SCREENSHOT_MAX_BYTES:
            logger.warning(
                "testmu_media_image_too_large",
                size=len(image_bytes),
                limit=settings.TESTMU_SCREENSHOT_MAX_BYTES,
            )
            return None

        mime_type = (
            response.headers.get("content-type", "image/png").split(";")[0].strip()
        )
        return await self._save_and_sign(image_bytes, mime_type, "TestMu screenshot")

    async def _save_and_sign(
        self, image_bytes: bytes, mime_type: str, description: str
    ) -> tuple[str, str, str] | None:
        if mime_type not in _EXTENSION_BY_MIME:
            mime_type = "image/png"
        saved = save_media_buffer(
            buffer=image_bytes,
            mime_type=mime_type,
            category=_MEDIA_CATEGORY,
            size=len(image_bytes),
        )
        disk_path = saved["path"]
        try:
            rel = Path(disk_path).relative_to(settings.BROWSER_MEDIA_PATH)
        except ValueError:
            rel = Path(disk_path).name
        media_url = sign_media_url(f"/browser-media/{Path(rel).as_posix()}")
        return disk_path, media_url, description


# Module-level singleton for local testing via ``adk web --extra_plugins=...``
# (see AdkWebServer._instantiate_extra_plugins). Passing the *instance* path
# here — rather than the class path — is required: when ADK is given a class
# path it instantiates via ``PluginClass(name=qualified_name)``, but this
# plugin's ``__init__`` (like every other plugin in ``src/plugins/``) takes no
# arguments, so that call would raise and the plugin would silently fail to
# load.
testmu_media_plugin = TestMuMediaPlugin()
