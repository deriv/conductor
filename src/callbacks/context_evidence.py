"""Reduce duplicate transport history without discarding unique evidence."""

from __future__ import annotations

import hashlib
import json

from google.adk.models.llm_request import LlmRequest

# Storage/cache hits and model-visible reinjection are deliberately independent.
REINJECT_FILE_CACHE_STATE_KEY = "_ctx_reinject_file_cache"


def deduplicate_file_reads(llm_request: LlmRequest) -> int:
    """Keep the latest exact response; replace only identical older copies.

    Include path, range, truncation metadata and content in the fingerprint. A
    changed file or range therefore stays intact. Keep function-call/result
    pairs intact and never reference evidence outside the current request.
    """
    seen: set[tuple[str, str]] = set()
    removed_chars = 0
    for content in reversed(llm_request.contents or []):
        for part in reversed(content.parts or []):
            response = part.function_response
            if response is None or response.name not in {
                "read_text_file",
                "load_skill_resource",
            }:
                continue
            payload = response.response
            if not isinstance(payload, dict) or payload.get("error"):
                continue
            try:
                serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False)
            except (TypeError, ValueError):
                continue
            if len(serialized) < 8_000:
                continue
            digest = hashlib.sha256(serialized.encode()).hexdigest()
            key = (response.name, digest)
            if key in seen:
                replacement = {
                    "duplicate_of_later_response": digest,
                    "path": payload.get("path") or payload.get("file_path"),
                    "message": "An identical full result is retained later in this request. "
                    "Use that exact evidence; targeted rereads remain available.",
                }
                response.response = replacement
                removed_chars += len(serialized) - len(json.dumps(replacement))
            else:
                seen.add(key)
    return removed_chars
