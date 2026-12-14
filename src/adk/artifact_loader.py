"""Shared ADK before_model_callback for injecting saved artifacts into LLM requests.

Tools that need the model to *see* an image cannot return bytes directly —
ADK wraps every tool result as opaque ``function_response`` JSON.  The working
pattern is:

1. Tool calls ``tool_context.save_artifact(...)`` with a ``types.Part`` that
   contains ``inline_data``.
2. Tool returns a text marker matching ``ARTIFACT_REF_PATTERN``.
3. This callback scans the most recent tool response for that marker and
   appends the loaded artifact as a real ``inline_data`` Part on the next
   model call.  Older references are replaced with a plain-text note so stale
   images are not re-injected every turn.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from src.logging import get_logger

logger = get_logger(__name__)

# Pattern used to find artifact refs; same pattern used to strip them so
# summarized/trimmed messages do not trigger re-injection on the next model call.
ARTIFACT_REF_PATTERN = re.compile(r"Artifact ID:\s*(\d+)\s*\n\s*Filename:\s*([^\s\n]+)")
ARTIFACT_REF_REPLACEMENT = "[screenshot taken]"


def _flatten_response_text(value: object) -> str:
    """Recursively collect every string value out of a function_response payload.

    ADK wraps tool results as ``types.Part(function_response=...)``, never as a
    plain text part, so the "Artifact ID: / Filename:" marker written by a tool
    lives inside ``function_response.response`` (a dict) rather than ``part.text``.
    Its exact location varies per tool, so this walks any dict/list/str shape
    uniformly instead of special-casing keys.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(_flatten_response_text(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(_flatten_response_text(v) for v in value)
    return ""


def _rewrite_response_strings(value: object, replace: Callable[[str], str]) -> object:
    """Recursively apply *replace* to every string value in a response payload.

    Mirrors ``_flatten_response_text``'s traversal so any artifact ref found there
    can also be rewritten in place without needing to know the payload's exact shape.
    """
    if isinstance(value, str):
        return replace(value)
    if isinstance(value, dict):
        return {k: _rewrite_response_strings(v, replace) for k, v in value.items()}
    if isinstance(value, list):
        return [_rewrite_response_strings(v, replace) for v in value]
    return value


async def _load_artifact_part(
    callback_context: CallbackContext, artifact_id: str, filename: str
) -> types.Part | None:
    """Load an artifact by filename, logging success/failure."""
    try:
        artifact_part = await callback_context.load_artifact(filename=filename)
    except Exception as e:
        logger.error(
            "artifactloader_failed_to_load_artifact",
            artifact_id=artifact_id,
            filename=filename,
            error=e,
        )
        return None
    if artifact_part:
        logger.info(
            "artifactloader_loaded_artifact", artifact_id=artifact_id, filename=filename
        )
    else:
        logger.warning(
            "artifactloader_artifact_not_found",
            artifact_id=artifact_id,
            filename=filename,
        )
    return artifact_part


async def load_artifact_references(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
    *,
    extra_reminder: Callable[[str, str], str | None] | None = None,
) -> LlmResponse | None:
    """Load artifacts only from the immediately preceding message.

    Scans conversation history for artifact references, but only injects
    images whose reference appears in the last content item (the most recent
    tool response).  References from earlier messages are replaced with a
    plain-text note so the model still knows an artifact was taken without
    paying the image-token cost for stale artifacts.

    Args:
        callback_context: Context containing agent information and artifact access.
        llm_request: The request being sent to the model.
        extra_reminder: Optional ``(source_text, filename) -> reminder | None``
            callback.  When it returns a string, that text Part is injected
            immediately before the artifact.

    Returns:
        None to allow the request to proceed with loaded artifacts.

    """
    agent_name = callback_context.agent_name
    logger.info(
        "artifactloader_checking_for_artifacts_to_load_for_agent", agent_name=agent_name
    )

    if not llm_request.contents:
        return None

    # --- Pass 1: collect every artifact reference in conversation order ---
    all_refs: list[tuple[int, str, str]] = []  # (content_index, artifact_id, filename)
    for idx, content in enumerate(llm_request.contents):
        if not content.parts:
            continue
        for part in content.parts:
            if hasattr(part, "text") and part.text:
                for artifact_id, filename in ARTIFACT_REF_PATTERN.findall(part.text):
                    all_refs.append((idx, artifact_id, filename))

            # Real tool results arrive as function_response parts (ADK wraps every
            # tool call this way), not as text parts, so the marker must also be
            # searched for inside the response payload itself.
            fr = getattr(part, "function_response", None)
            if fr is not None and fr.response:
                flattened = _flatten_response_text(fr.response)
                for artifact_id, filename in ARTIFACT_REF_PATTERN.findall(flattened):
                    all_refs.append((idx, artifact_id, filename))

    if not all_refs:
        logger.debug("artifactloader_no_artifacts_to_load")
        return None

    # Only load artifacts whose reference appears in the last content message.
    last_content_idx = len(llm_request.contents) - 1
    recent_filenames: set[str] = {
        fn for idx, _, fn in all_refs if idx == last_content_idx
    }
    logger.info(
        f"[ArtifactLoader] Found {len(all_refs)} artifact ref(s); "
        f"loading {len(recent_filenames)} from the previous message "
        f"(content index {last_content_idx})"
    )

    def _replace_stale(text: str) -> str:
        return ARTIFACT_REF_PATTERN.sub(
            lambda m: (
                m.group(0)
                if m.group(2) in recent_filenames
                else ARTIFACT_REF_REPLACEMENT
            ),
            text,
        )

    # --- Pass 2: rebuild parts, injecting only recent artifacts ---
    artifacts_loaded = 0

    for content in llm_request.contents:
        if not content.parts:
            continue

        new_parts: list[types.Part] = []
        for part in content.parts:
            text = part.text if hasattr(part, "text") else None
            fr = getattr(part, "function_response", None)

            if text:
                matches = ARTIFACT_REF_PATTERN.findall(text)
                if not matches:
                    new_parts.append(part)
                    continue

                has_recent = any(fn in recent_filenames for _, fn in matches)
                if has_recent:
                    new_parts.append(types.Part(text=_replace_stale(text)))
                else:
                    new_parts.append(
                        types.Part(
                            text=ARTIFACT_REF_PATTERN.sub(
                                ARTIFACT_REF_REPLACEMENT, text
                            )
                        )
                    )

                for artifact_id, filename in matches:
                    if filename not in recent_filenames:
                        continue
                    artifact_part = await _load_artifact_part(
                        callback_context, artifact_id, filename
                    )
                    if artifact_part:
                        if extra_reminder is not None:
                            reminder = extra_reminder(text, filename)
                            if reminder:
                                new_parts.append(types.Part(text=reminder))
                        new_parts.append(artifact_part)
                        artifacts_loaded += 1
                continue

            # Real tool results arrive as function_response parts, so the same
            # artifact-ref rewrite/injection must apply there too.
            if fr is not None and fr.response:
                flattened = _flatten_response_text(fr.response)
                matches = ARTIFACT_REF_PATTERN.findall(flattened)
                if not matches:
                    new_parts.append(part)
                    continue

                rewritten_response = _rewrite_response_strings(
                    fr.response, _replace_stale
                )
                new_parts.append(
                    types.Part(
                        function_response=fr.model_copy(
                            update={"response": rewritten_response}
                        )
                    )
                )

                for artifact_id, filename in matches:
                    if filename not in recent_filenames:
                        continue
                    artifact_part = await _load_artifact_part(
                        callback_context, artifact_id, filename
                    )
                    if artifact_part:
                        if extra_reminder is not None:
                            reminder = extra_reminder(flattened, filename)
                            if reminder:
                                new_parts.append(types.Part(text=reminder))
                        new_parts.append(artifact_part)
                        artifacts_loaded += 1
                continue

            new_parts.append(part)

        content.parts[:] = new_parts

    if artifacts_loaded > 0:
        logger.info(
            f"[ArtifactLoader] Injected {artifacts_loaded} recent artifact(s) "
            f"(skipped {len(all_refs) - artifacts_loaded} older)"
        )

    return None
