"""Callbacks for managing browser screenshot artifacts."""

import base64
import time
import uuid
from copy import deepcopy
from pathlib import Path

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from src.adk.artifact_loader import (
    ARTIFACT_REF_PATTERN,
    ARTIFACT_REF_REPLACEMENT,
    _flatten_response_text,
    _rewrite_response_strings,
    load_artifact_references,
)
from src.browser.browser_tool import _derive_session_profile
from src.logging import get_logger

logger = get_logger(__name__)

# Re-export so existing importers (tests, context summarization) keep working.
__all__ = [
    "ARTIFACT_REF_PATTERN",
    "ARTIFACT_REF_REPLACEMENT",
    "_flatten_response_text",
    "_rewrite_response_strings",
    "load_screenshot_artifacts",
    "save_screenshot_artifact",
]


async def save_screenshot_artifact(
    tool: BaseTool,
    args: dict,
    tool_context: ToolContext,
    tool_response: dict,
) -> dict | None:
    """Save screenshot images as artifacts instead of returning base64 data.

    This callback runs AFTER the browser tool executes a screenshot action.
    It extracts the base64 image from the tool response, saves it as an artifact
    using ToolContext.save_artifact(), and returns a modified response with
    the artifact reference instead of the raw base64 data.

    Args:
        tool: The tool that was executed
        args: Arguments passed to the tool
        tool_context: Tool context with save_artifact capability
        tool_response: The tool's response dictionary

    Returns:
        Modified tool response with artifact reference, or None to use original

    """
    # Only process browser tool screenshot actions
    # Note: tool.name is set to "browser_tool" in browser_tool.py
    # ADK passes function_call.args directly; for the browser tool the LLM
    # sends browser_tool(args={action: ..., ...}), so the action is nested one level
    # under the "args" key.  Check both locations for robustness.
    nested_args = args.get("args") if isinstance(args.get("args"), dict) else {}
    action = args.get("action") or nested_args.get("action")
    is_browser_screenshot = tool.name == "browser_tool" and action == "screenshot"
    if not is_browser_screenshot:
        logger.debug(
            "artifactsaver_skipping_tool_name_action", name=tool.name, action=action
        )
        return None

    logger.info("artifactsaver_processing_screenshot_result_for_artifact_stor")

    try:
        # Tool response structure: {"content": [...], "details": {...}}
        # Look for base64 image data in the response
        content = tool_response.get("content", [])

        # Find base64 image in content
        base64_image = None
        media_type = "image/png"

        for item in content:
            if isinstance(item, dict):
                # Check for base64 image structure
                if item.get("type") == "image" and "source" in item:
                    source = item["source"]
                    if source.get("type") == "base64" and "data" in source:
                        base64_image = source["data"]
                        media_type = source.get("media_type", "image/png")
                        break
                # Check for inline_data structure
                elif "inline_data" in item:
                    inline_data = item["inline_data"]
                    if "data" in inline_data:
                        # Data is already bytes, encode to base64
                        image_bytes = inline_data["data"]
                        base64_image = base64.b64encode(image_bytes).decode("utf-8")
                        media_type = inline_data.get("mime_type", "image/png")
                        break

        # If no embedded base64, try reading from the saved media file on disk.
        # browser_tool saves screenshots to BROWSER_MEDIA_PATH
        # and includes a text entry like "Screenshot saved to: /browser-media/...".
        if not base64_image:
            from src.config.settings import settings as _settings

            screenshot_url_path: str | None = tool_response.get("_slack_screenshot_url")
            if not screenshot_url_path:
                # Fall back to extracting the path from the text content
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "text":
                        text = item.get("text", "")
                        if text.startswith("Screenshot saved to: /browser-media/"):
                            screenshot_url_path = text.removeprefix(
                                "Screenshot saved to: "
                            )
                            break

            if screenshot_url_path and screenshot_url_path.startswith(
                "/browser-media/"
            ):
                # screenshot_url_path may be signed (e.g. "...png?exp=...&sig=...")
                # via sign_media_url(); strip the query string before resolving
                # the on-disk path or local_path.exists() always misses.
                unsigned_path = screenshot_url_path.split("?", 1)[0]
                rel_path = unsigned_path.removeprefix("/browser-media/")
                local_path = Path(_settings.BROWSER_MEDIA_PATH) / rel_path
                if local_path.exists():
                    image_bytes = local_path.read_bytes()
                    base64_image = base64.b64encode(image_bytes).decode("utf-8")
                    suffix = local_path.suffix.lower()
                    media_type = {
                        ".png": "image/png",
                        ".jpg": "image/jpeg",
                        ".jpeg": "image/jpeg",
                        ".webp": "image/webp",
                        ".gif": "image/gif",
                    }.get(suffix, "image/png")
                    logger.info(
                        "artifactsaver_loaded_screenshot_from_disk_bytes",
                        local_path=local_path,
                        len=len(image_bytes),
                    )
                else:
                    logger.debug(
                        "artifactsaver_screenshot_file_not_found_on_disk",
                        local_path=local_path,
                    )

        if not base64_image:
            logger.debug("artifactsaver_no_image_data_found_in_screenshot_result")
            return None

        # Decode base64 to bytes
        image_bytes = base64.b64decode(base64_image)

        logger.info(
            "artifactsaver_saving_screenshot_artifact_bytes",
            len=len(image_bytes),
            media_type=media_type,
        )

        # Determine file extension from MIME type
        extension_map = {
            "image/png": ".png",
            "image/jpeg": ".jpg",
            "image/jpg": ".jpg",
            "image/gif": ".gif",
            "image/webp": ".webp",
        }
        extension = extension_map.get(media_type, ".png")

        # Generate a unique filename scoped to the current invocation profile so
        # screenshots from different users never collide on the artifact store.
        session_profile = _derive_session_profile(tool_context.invocation_id)
        timestamp = int(time.time() * 1000)
        unique_id = str(uuid.uuid4())[:8]
        filename = f"screenshot_{session_profile}_{timestamp}_{unique_id}{extension}"

        # Create artifact Part with inline_data
        artifact_part = types.Part(
            inline_data=types.Blob(mime_type=media_type, data=image_bytes)
        )

        # Save as artifact using ToolContext
        # Returns an integer artifact ID
        artifact_id = await tool_context.save_artifact(
            filename=filename,
            artifact=artifact_part,
            custom_metadata={
                "action": "screenshot",
                "size_bytes": len(image_bytes),
                "mime_type": media_type,
            },
        )

        logger.info(
            "artifactsaver_screenshot_saved_as_artifact_id",
            artifact_id=artifact_id,
            filename=filename,
        )

        # Create modified response without base64 data
        modified_response = deepcopy(tool_response)

        # Replace content with artifact reference.
        # Preserve the original disk URL path so the agent can still derive the
        # absolute filesystem path (e.g. for upload_screenshot_to_github) using the
        # "Screenshot saved to: /browser-media/..." convention taught in the prompt.
        disk_path_note = (
            f"\nScreenshot saved to: {screenshot_url_path}"
            if screenshot_url_path
            else ""
        )
        modified_response["content"] = [
            {
                "type": "text",
                "text": (
                    f"Screenshot captured and saved as artifact.\n"
                    f"Artifact ID: {artifact_id}\n"
                    f"Filename: {filename}"
                    f"{disk_path_note}"
                ),
            }
        ]

        # Add artifact reference to details
        if "details" not in modified_response:
            modified_response["details"] = {}
        modified_response["details"]["artifact_id"] = artifact_id
        modified_response["details"]["filename"] = filename
        modified_response["details"]["mime_type"] = media_type
        modified_response["details"]["size_bytes"] = len(image_bytes)

        logger.info("artifactsaver_screenshot_artifact_saved_successfully")
        return modified_response

    except Exception as e:
        logger.error("artifactsaver_failed_to_save_screenshot_artifact", error=e)
        logger.error("artifactsaver_falling_back_to_original_response")
        # Return None to use original response if artifact saving fails
        return None


async def load_screenshot_artifacts(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> LlmResponse | None:
    """Load screenshot artifacts; thin wrapper around the shared loader."""
    return await load_artifact_references(
        callback_context,
        llm_request,
    )
