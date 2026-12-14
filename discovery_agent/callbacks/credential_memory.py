"""Callbacks for long-term memory (credentials + procedures) in the Web Quality Automation Engineer.

Two stores are maintained, both persisted in ``storage_app_states`` under
``app_name = 'discovery_agent'`` in a single shared row — fully persistent,
shared by all users, and independent of which session or entry-point (Slack
orchestrator, cron, CI, direct endpoint) is currently active.

Reads and writes bypass ``callback_context.state`` intentionally.  ADK routes
``app:*`` state keys to ``storage_app_states`` for the *current session's*
``app_name``.  When the Web Quality Automation Engineer runs as a sub-agent of the
slack orchestrator the session's ``app_name`` is ``slack_orchestrator``, so any
``app:``-prefixed state read/write would target the wrong row.  Using direct
Supabase calls (via ``memory_storage``) always targets
``(app_name='discovery_agent', user_email='shared')``.

**Credentials** (``_credentials`` key in the discovery_agent state JSON)
  Login details and non-secret context.  Non-secret values are re-injected;
  password values remain in the store and are referenced by key at tool time.

**Procedures** (``_procedures`` key in the discovery_agent state JSON)
  Named step-by-step flows (login, signup, checkout…).  Procedure names only
  are injected every turn; full steps are fetched on demand via search_procedures.

Both blocks are combined into a single user message followed by a model-role
acknowledgement so that Claude's alternating-role requirement is never violated
regardless of what other callbacks inject.

Both blocks are tagged with header/footer delimiters so ``context_compression``
strips the whole memory message from summaries — they are re-injected fresh
each turn from ``storage_app_states`` and must never be persisted in the summary.

SECURITY NOTE: ``_build_credentials_block`` never renders password values.
Only password key names are made available to the model; credential-aware tools
resolve the value immediately before input.  A response scrubber also removes
any stored password value from model prose as defence in depth.
"""

import asyncio
import re

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from src.logging import get_logger

from ..memory_storage import (
    get_credentials as _get_credentials_direct,
)
from ..memory_storage import (
    get_procedures as _get_procedures_direct,
)
from ..memory_storage import (
    mutate_credentials as _mutate_credentials_direct,
)
from ..tools.credential_memory import (
    credential_key_forbidden,
    credential_key_is_password,
    credential_value_invalid,
)

logger = get_logger(__name__)

# Marker pattern the prompt instructs the model to emit for passive saves.
# Format: [SAVE_CREDENTIAL key=value]
# Values may contain any character except the closing bracket.
_SAVE_MARKER_RE = re.compile(
    r"\[SAVE_CREDENTIAL\s+([a-zA-Z0-9_]+)=([^\]]+)\]",
    re.IGNORECASE,
)

# Header/footer delimiters — context_compression.py strips the whole combined
# memory message from summarization using these markers.
_CREDS_BLOCK_HEADER = (
    "[REMEMBERED CREDENTIALS — shared across all sessions of the discovery_agent]"
)
_CREDS_BLOCK_FOOTER = "[END REMEMBERED CREDENTIALS]"
_PROC_BLOCK_HEADER = (
    "[REMEMBERED PROCEDURES — shared across all sessions of the discovery_agent]"
)
_PROC_BLOCK_FOOTER = "[END REMEMBERED PROCEDURES]"

# The combined memory user message always starts with this sentinel so
# context_compression.py can identify and strip it in a single check.
_MEMORY_BLOCK_SENTINEL = _CREDS_BLOCK_HEADER

# Model-role acknowledgement that follows the memory user message.
# context_compression.py strips this too so it never appears in summaries.
_MEMORY_ACK_TEXT = (
    "[Long-term memory context loaded — credentials and procedures available.]"
)

# Keep old names as aliases so existing references in tests/docs still work.
_BLOCK_HEADER = _CREDS_BLOCK_HEADER
_BLOCK_FOOTER = _CREDS_BLOCK_FOOTER

_MAX_REDACTION_NESTING = 64
_REDACTION_DEPTH_MARKER = "[REDACTED_CONTENT_DEPTH_LIMIT]"


def _build_credentials_block(credentials: dict[str, str]) -> str:
    """Render the credential block injected before every model call.

    Password values are deliberately withheld from model context. The model
    receives the key name and passes it to a credential-aware input tool.
    """
    lines = [_CREDS_BLOCK_HEADER]
    lines.append(
        "The following credentials are already stored and should be used automatically."
    )
    lines.append(
        "Do NOT ask the user to re-enter any of these unless they explicitly say they want to change one."
    )
    lines.append("")
    for key, value in credentials.items():
        if credential_key_is_password(key):
            lines.append(
                f"  - {key} = [STORED; use credential_key={key!r}; value hidden]"
            )
        else:
            lines.append(f"  - {key} = {value}")
    lines.append("")
    lines.append("AUTOMATIC UPDATE RULES (apply every turn without being asked):")
    lines.append(
        "  1. If the user explicitly supplies a value for a stored password key, call "
        "update_credential(key, new_value) immediately; the old value is hidden, so do "
        "not compare or claim that it matches. For a stored non-secret key, update it "
        "only when the supplied value differs from what is shown above."
    )
    lines.append(
        "  2. If the user's message contains a credential key/value pair that is NOT listed above "
        "— call save_credential(key, value) immediately."
    )
    lines.append(
        "  3. Never ask the user whether to save or update. Do it automatically, then confirm: "
        '"I\'ve saved/updated your <key> for all future sessions."'
    )
    lines.append(
        "  4. NEVER save API keys, access keys, tokens, or other infrastructure secrets "
        "(TESTMU_*, MAILISK_API_KEY, GH_TOKEN, OPENAI_*, BINANCE_*, etc.). "
        "Only test-account passwords (and emails/usernames/URLs/env context) belong here."
    )
    lines.append(_CREDS_BLOCK_FOOTER)
    return "\n".join(lines)


def _redact_secret_values(
    value: object,
    secrets: list[str],
    depth: int = 0,
) -> object:
    """Return a copy of model-generated data with stored passwords removed."""
    if depth > _MAX_REDACTION_NESTING:
        return _REDACTION_DEPTH_MARKER
    if isinstance(value, str):
        cleaned = value
        for secret in secrets:
            pattern = re.escape(secret)
            if len(secret.strip()) < 8:
                # Legacy short values are invalid for new writes, but may still
                # exist in storage. Redact them only as standalone values so a
                # value such as "ab" cannot corrupt every occurrence in words.
                pattern = rf"(?<!\w){pattern}(?!\w)"
            cleaned = re.sub(
                pattern,
                "[REDACTED_STORED_CREDENTIAL]",
                cleaned,
                flags=re.IGNORECASE,
            )
        return cleaned
    if isinstance(value, dict):
        return {
            key: _redact_secret_values(item, secrets, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_secret_values(item, secrets, depth + 1) for item in value]
    return value


def _redact_stored_passwords_from_response(
    llm_response: LlmResponse,
    credentials: dict[str, str],
) -> None:
    """Remove stored passwords from every model-authored text-bearing part."""
    if not llm_response.content:
        return
    secrets = sorted(
        {
            value
            for key, value in credentials.items()
            if credential_key_is_password(key)
            and isinstance(value, str)
            and value.strip()
        },
        key=len,
        reverse=True,
    )
    if not secrets:
        return
    for part in llm_response.content.parts or []:
        if not isinstance(part, types.Part):
            continue
        if part.text:
            part.text = str(_redact_secret_values(part.text, secrets))
        if part.function_call and part.function_call.args:
            part.function_call.args = _redact_secret_values(
                part.function_call.args, secrets
            )
        if part.executable_code and part.executable_code.code:
            part.executable_code.code = str(
                _redact_secret_values(part.executable_code.code, secrets)
            )
        if part.code_execution_result and part.code_execution_result.output:
            part.code_execution_result.output = str(
                _redact_secret_values(part.code_execution_result.output, secrets)
            )


def _build_procedures_block(procedures: dict[str, str]) -> str:
    """Render the procedures index injected before every model call.

    Only procedure **names** are listed here to keep the per-turn token cost
    constant regardless of how many procedures are stored or how long their
    steps are.  The agent calls ``search_procedures(name)`` to retrieve the
    full steps for a specific procedure just before it needs to execute it.
    """
    names = list(procedures.keys())
    lines = [_PROC_BLOCK_HEADER]
    lines.append(
        f"The following {len(names)} test procedure(s) are stored in long-term memory."
    )
    lines.append(
        "Before executing a known flow, check whether the user supplied explicit steps in their message."
    )
    lines.append(
        "  - If the user provided numbered/detailed steps: execute those directly. Do NOT call search_procedures."
    )
    lines.append(
        "  - If the user referred to a flow by name without steps: call search_procedures(name) to retrieve the full steps."
    )
    lines.append("Do NOT rediscover a flow via the browser if it already exists here.")
    lines.append("")
    for name in names:
        lines.append(f"  - {name}")
    lines.append("")
    lines.append(
        "If a procedure no longer works after following its steps, "
        "call update_procedure(name, corrected_steps) immediately."
    )
    lines.append(_PROC_BLOCK_FOOTER)
    return "\n".join(lines)


async def inject_credentials_into_context(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> LlmResponse | None:
    """Before-model callback: prepend stored credentials and procedures to the LLM request.

    Inserts exactly **two** synthetic messages at the very front of
    ``llm_request.contents`` (before the first real user turn):

    1. A single ``user`` message whose text starts with ``_CREDS_BLOCK_HEADER``
       and contains both the credentials block and (if any procedures exist) the
       procedures block separated by a blank line.  Combining both blocks into
       one message prevents consecutive ``user`` role entries which would violate
       Claude's alternating-role requirement.

    2. A ``model`` acknowledgement (``_MEMORY_ACK_TEXT``) so that the very next
       real user message is always preceded by a model turn — regardless of what
       other before-model callbacks (e.g. ``load_screenshot_artifacts``) inject.

    Both the combined user message and the model ack are stripped by
    ``context_compression._strip_long_term_memory_messages`` before
    summarisation; they are re-injected fresh every turn from
    ``storage_app_states`` and must never be persisted in a summary.

    PostgREST reads run off the event loop so this callback cannot freeze
    Slack ``ensure_session`` connects.

    SECURITY: key names are logged here; the block text (which contains values)
    is intentionally NOT logged.
    """
    credentials, procedures = await asyncio.to_thread(
        lambda: (_get_credentials_direct(), _get_procedures_direct())
    )

    if not credentials and not procedures:
        logger.debug("longtermmemory_nothing_stored_skipping_injection")
        return None

    parts: list[str] = []

    if credentials:
        # Log key names only — values must not appear in log output.
        logger.info(
            "[LongTermMemory] Injecting credential key(s): %s",
            list(credentials.keys()),
        )
        parts.append(_build_credentials_block(credentials))

    if procedures:
        logger.info(
            "[LongTermMemory] Injecting procedure(s): %s",
            list(procedures.keys()),
        )
        parts.append(_build_procedures_block(procedures))

    combined_text = "\n\n".join(parts)

    memory_user_msg = types.Content(
        role="user",
        parts=[types.Part(text=combined_text)],
    )
    # Model-role ack keeps alternating roles intact for Claude.
    memory_model_ack = types.Content(
        role="model",
        parts=[types.Part(text=_MEMORY_ACK_TEXT)],
    )

    existing = list(llm_request.contents or [])
    llm_request.contents = [memory_user_msg, memory_model_ack] + existing

    return None


async def extract_and_save_credentials(
    callback_context: CallbackContext,
    llm_response: LlmResponse,
) -> LlmResponse | None:
    """After-model callback: persist any [SAVE_CREDENTIAL key=value] markers.

    This is a passive / fallback path.  The primary path is the agent calling
    ``save_credential`` or ``update_credential`` tools directly.  However, if
    the model emits a marker in its text output (as instructed by the prompt),
    we capture it here so credentials are never silently dropped.

    Markers are stripped from the final response text before it reaches the
    user to avoid leaking raw values in the chat.
    """
    if not llm_response or not llm_response.content:
        return None

    credentials = await asyncio.to_thread(_get_credentials_direct)

    # Fast path: skip iteration entirely if no markers exist anywhere in the response.
    full_text = " ".join(
        part.text
        for part in (llm_response.content.parts or [])
        if isinstance(part, types.Part) and part.text
    )
    if not _SAVE_MARKER_RE.search(full_text):
        _redact_stored_passwords_from_response(llm_response, credentials)
        return None

    new_parts: list[types.Part | None] = []
    pending_updates: dict[str, str] = {}

    for part in llm_response.content.parts or []:
        if not isinstance(part, types.Part) or not part.text:
            new_parts.append(part)
            continue

        text = part.text
        matches = _SAVE_MARKER_RE.findall(text)

        for matched_key, matched_value in matches:
            cred_key = matched_key.strip()
            cred_value = matched_value.strip()
            forbidden = credential_key_forbidden(cred_key)
            if forbidden:
                logger.info(
                    "[CredentialMemory] refused inline marker for forbidden key '%s'",
                    cred_key,
                )
                continue
            invalid = credential_value_invalid(cred_key, cred_value)
            if invalid:
                logger.info(
                    "[CredentialMemory] refused inline marker with invalid value "
                    "for key '%s'",
                    cred_key,
                )
                continue
            pending_updates[cred_key] = cred_value

        # Strip all markers from the text to avoid surfacing them to the user
        cleaned = _SAVE_MARKER_RE.sub("", text).strip()
        new_parts.append(types.Part(text=cleaned) if cleaned else None)

    if pending_updates:

        def apply_updates(current: dict[str, str]) -> tuple[dict[str, str], set[str]]:
            existing = set(current)
            current.update(pending_updates)
            return dict(current), existing

        credentials, existing = await asyncio.to_thread(
            _mutate_credentials_direct,
            apply_updates,
        )
        for cred_key in pending_updates:
            logger.info(
                "[CredentialMemory] %s credential key '%s' via inline marker",
                "Updated" if cred_key in existing else "Saved",
                cred_key,
            )

    # Rebuild content with cleaned parts (drop None entries), including when a
    # forbidden marker was refused. No marker or its value may reach the user.
    llm_response.content.parts = [p for p in new_parts if p is not None]
    _redact_stored_passwords_from_response(llm_response, credentials)

    return None
