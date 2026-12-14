"""Callbacks for managing conversation context length via summarization."""

import json
import math
import re
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from src.callbacks.context_evidence import (
    REINJECT_FILE_CACHE_STATE_KEY,
    deduplicate_file_reads,
)
from src.callbacks.context_manager import (
    _LAST_ESTIMATED_PROMPT_STATE_KEY,
    _enforce_post_summarization_budget,
    _ensure_pinned_goal_async,
    _maybe_invalidate_summary_for_new_instruction,
    _prepend_pinned_goal,
    count_tokens,
    prompt_calibration_ratio,
    warn_on_calibration_drift,
)
from src.config.agent_registry import get_domain_hints
from src.config.context_budget import (
    resolve_effective_limit,
    resolve_hard_input_ceiling,
)
from src.llm.auxiliary_completion import auxiliary_acompletion_content
from src.logging import get_logger

from ..config.settings import settings
from .artifact_management import ARTIFACT_REF_PATTERN, ARTIFACT_REF_REPLACEMENT
from .credential_memory import (
    _CREDS_BLOCK_HEADER,
    _MEMORY_ACK_TEXT,
    _PROC_BLOCK_HEADER,
)

logger = get_logger(__name__)

# Session-state keys used to persist summarised history across ADK turns.
# ADK rebuilds llm_request.contents from session events on every call, so
# in-place modifications to the request are lost.  We serialise the result
# of every summarisation into callback_context.state so it can be re-applied
# before we check token counts on the next turn.
_SUMMARY_STATE_KEY = "_ctx_summary"  # serialised list[Content model_dump dicts]
_SUMMARY_COUNT_KEY = "_ctx_original_count"  # how many session msgs are covered
_PINNED_GOAL_KEY = (
    "_ctx_pinned_goal"  # current user instruction; replaced on a new instruction
)
_FILE_CACHE_STATE_KEY = "_ctx_file_cache"  # dict[cache_key, result] for read_text_file
_SKILL_CACHE_STATE_KEY = (
    "_ctx_skill_cache"  # dict[skill_name, instructions] for load_skill
)
# Survives context compression so the agent does not re-check duplicates /
# re-screenshot / re-file the same bugs after every overflow summarize.
_BUG_FILING_STATE_KEY = "_ctx_bug_filing_ledger"
_VERIFICATION_STATE_KEY = "_ctx_verification_ledger"

# Output reservation: both self-managed agents set max_tokens to the large
# output ceiling. Providers bill input + reserved output against one window,
# so the trigger must subtract this (see src/config/context_budget.py).

# Max tokens reserved for the session context block (goal + previous steps)
MAX_SESSION_CONTEXT_TOKENS = 500
# Max transcript length (chars) sent to LLM for goal/steps extraction
MAX_TRANSCRIPT_FOR_GOAL_STEPS = 20_000

# Caps for re-injected caches (characters) — prevents unbounded context growth.
# Values come from settings (see DISCOVERY_*_CACHE_* / .env.example).

_FILE_CACHE_SECTION_MARKER = "## FILE CACHE — previously read file contents"
_SKILL_CACHE_SECTION_MARKER = "## SKILL CACHE — previously loaded skill instructions"
_BUG_FILING_SECTION_MARKER = "## BUG FILING LEDGER"
_VERIFICATION_INPUT_START = "## VERIFICATION FACT LEDGER — durable exact inputs"
_VERIFICATION_INPUT_END = "## END VERIFICATION FACT LEDGER"
_VERIFICATION_SECTION_MARKER = "## VERIFICATION CHECKPOINT LEDGER"
_FILE_CACHE_MSG_PREFIX = "[FILE CACHE"
_SKILL_CACHE_MSG_PREFIX = "[SKILL CACHE —"
_BUG_FILING_MSG_PREFIX = "[BUG FILING LEDGER"
_VERIFICATION_MSG_PREFIX = "[VERIFICATION LEDGER"
_FILE_CACHE_ACK = "[File cache loaded.]"
_SKILL_CACHE_ACK = "[Skill cache loaded.]"
_BUG_FILING_ACK = "[Bug filing ledger loaded.]"
_VERIFICATION_ACK = "[Verification ledger loaded.]"
_VERIFY_FACT_RE = re.compile(
    r"(?im)^VERIFY-FACT:\s*"
    r"(reachability|openspec|feature|usability|pagespeed|final)\s*\|\s*"
    r"(PASS|FAIL|BLOCKED|N/A)\s*\|\s*(.{1,500})$"
)
_VERIFY_TRAILER_RE = re.compile(
    r"(?im)^(SPEC-MATCH:\s*(?:COMPLETE|MISMATCH)|"
    r"FEATURE-IMPLEMENTED:\s*(?:YES|NO|N/A))\s*$"
)

_BUG_FILING_MAX_FILED = 40
_BUG_FILING_MAX_CHECKS = 40
_BUG_FILING_MAX_SCREENSHOTS = 40
_BUG_FILING_MAX_SLACK_POSTS = 100


def _sanitize_tool_result_caches(state: Any) -> tuple[int, int]:
    """Remove cache entries created by the legacy skill-tool argument mismatch.

    Older callbacks keyed ``load_skill`` with the missing ``name`` argument and
    ``load_skill_resource`` with the missing ``path`` argument. Persisted sessions
    can therefore contain a poisoned empty skill key or ``<skill>/`` resource key
    even after the callback code is upgraded. Remove those entries before lookup
    or context injection so an already-affected session heals in place.
    """
    removed_skills = 0
    skill_cache = state.get(_SKILL_CACHE_STATE_KEY, {})
    if isinstance(skill_cache, dict):
        cleaned_skills = {
            key: value
            for key, value in skill_cache.items()
            if isinstance(key, str) and bool(key.strip())
        }
        removed_skills = len(skill_cache) - len(cleaned_skills)
        if removed_skills:
            state[_SKILL_CACHE_STATE_KEY] = cleaned_skills

    removed_resources = 0
    file_cache = state.get(_FILE_CACHE_STATE_KEY, {})
    if isinstance(file_cache, dict):
        cleaned_files = {
            key: value
            for key, value in file_cache.items()
            if isinstance(key, str) and bool(key.strip()) and not key.endswith("/")
        }
        removed_resources = len(file_cache) - len(cleaned_files)
        if removed_resources:
            state[_FILE_CACHE_STATE_KEY] = cleaned_files

    if removed_skills or removed_resources:
        logger.warning(
            "tool_result_cache_legacy_entries_removed",
            removed_skills=removed_skills,
            removed_resources=removed_resources,
        )
    return removed_skills, removed_resources


async def handle_context_length(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> LlmResponse | None:
    """Summarize conversation history when context exceeds the token limit.

    This callback inspects the LLM request before each model call and
    automatically summarizes the full conversation history into a single
    context message when the total token count exceeds the configured limit.

    Summarization awaits LiteLLM ``acompletion`` so the uvicorn loop can still
    accept Slack ``ensure_session`` connects. Do NOT wrap with
    ``asyncio.to_thread``: LiteLLM logging may need the same loop (deadlock).
    """
    agent_name = callback_context.agent_name
    logger.debug("contextmanager_checking_context_for_agent", agent_name=agent_name)

    MAX_TOKEN_LIMIT = settings.WEB_QUALITY_AUTOMATION_ENGINEER_MAX_CONTEXT_TOKENS
    reserved_output = settings.ANTHROPIC_AGENT_LARGE_OUTPUT_MAX_TOKENS
    # The stricter of the configured limit and what the model's real window
    # accepts once the output reservation + safety margin are subtracted.
    # EFFECTIVE_LIMIT (the summarization trigger) is 90% of that hard wall,
    # not 90% of the configured number alone, so a request that fits the
    # configured limit can't still exceed the provider's actual window once
    # output is added on top.
    HARD_CEILING = resolve_hard_input_ceiling(
        MAX_TOKEN_LIMIT, llm_request.model, reserved_output
    )
    EFFECTIVE_LIMIT = resolve_effective_limit(
        MAX_TOKEN_LIMIT, llm_request.model, reserved_output
    )
    goal_flash_token_floor = int(EFFECTIVE_LIMIT * 0.5)
    domain_hints = get_domain_hints(agent_name)

    # Capture the number of messages ADK built from the raw session events
    # *before* we apply any stored summary.  This is what we store in state so
    # the next call knows how many original session messages to skip.
    original_session_count = len(llm_request.contents or [])

    system_tokens_pre = count_tokens(llm_request.config.system_instruction)
    conversation_tokens_pre = count_tokens(llm_request.contents or [])
    total_pre = system_tokens_pre + conversation_tokens_pre
    allow_goal_flash_llm = total_pre >= goal_flash_token_floor

    # Persist the user's current instruction so it survives summarization.
    if llm_request.contents:
        await _ensure_pinned_goal_async(
            callback_context,
            list(llm_request.contents),
            domain_hints,
            allow_goal_flash_llm=allow_goal_flash_llm,
        )

    _capture_verification_context(callback_context, llm_request.contents or [])

    # Re-apply any summary persisted during a previous turn.  ADK rebuilds
    # llm_request.contents from the full session event log on every call, so
    # in-place edits from the last turn are gone — we must restore them here.
    _apply_stored_summary(callback_context, llm_request)

    # Re-inject cached file contents so the model always has previously read
    # files available without extra tool-call round-trips.
    _inject_file_cache_context(callback_context, llm_request)

    # Re-inject loaded skill instructions so the model always has skill
    # guidance even after context compression erases the load_skill responses.
    _inject_skill_cache_context(callback_context, llm_request)

    # Re-inject filed issues / duplicate checks / bug screenshots so the agent
    # does not restart the bug-filing loop after every overflow summarize.
    _inject_bug_filing_context(callback_context, llm_request)
    _inject_verification_context(callback_context, llm_request)

    # Safety net: always strip orphaned tool results after applying stored summary
    if llm_request.contents:
        cleaned = _strip_orphaned_tool_results(list(llm_request.contents))
        llm_request.contents.clear()
        llm_request.contents.extend(cleaned)

    system_tokens = count_tokens(llm_request.config.system_instruction)
    conversation_tokens = count_tokens(llm_request.contents)
    # Tool declarations are part of the prompt the provider bills — same
    # as the shared guard. Calibration still covers screenshots injected
    # after this callback; it must not be the only thing counting tools.
    tool_tokens = count_tokens(llm_request.config.tools if llm_request.config else None)
    fixed_tokens = system_tokens + tool_tokens
    total_tokens = fixed_tokens + conversation_tokens

    calibration_ratio = prompt_calibration_ratio(callback_context.state)
    warn_on_calibration_drift(
        callback_context.state, calibration_ratio, agent_name=agent_name
    )
    calibrated_total_tokens = math.ceil(total_tokens * calibration_ratio)

    logger.debug(
        "contextmanager_token_usage",
        total_tokens=total_tokens,
        calibrated_total_tokens=calibrated_total_tokens,
        calibration_ratio=calibration_ratio,
        effective_limit=EFFECTIVE_LIMIT,
        system_tokens=system_tokens,
        tool_tokens=tool_tokens,
        conversation_tokens=conversation_tokens,
        max_token_limit=MAX_TOKEN_LIMIT,
        hard_ceiling=HARD_CEILING,
    )

    # If within limits, proceed normally
    if calibrated_total_tokens <= EFFECTIVE_LIMIT:
        logger.debug("contextmanager_context_within_limits_proceeding")
        # Dedupe only the outgoing request, never evidence fed to or persisted
        # by the summarizer. A stored pointer may outlive its retained result.
        if callback_context.state.get(REINJECT_FILE_CACHE_STATE_KEY) is False:
            deduplicate_file_reads(llm_request)
        callback_context.state[_LAST_ESTIMATED_PROMPT_STATE_KEY] = (
            fixed_tokens + count_tokens(llm_request.contents)
        )
        return None

    # Context exceeded — summarize the full conversation history
    logger.warning(
        "contextmanager_context_overflow_summarizing",
        total_tokens=total_tokens,
        calibrated_total_tokens=calibrated_total_tokens,
        calibration_ratio=calibration_ratio,
        effective_limit=EFFECTIVE_LIMIT,
        system_tokens=system_tokens,
        tool_tokens=tool_tokens,
        conversation_tokens=conversation_tokens,
    )

    if not llm_request.contents:
        logger.error("contextmanager_no_conversation_history_to_summarize")
        return None

    target_conversation_tokens = EFFECTIVE_LIMIT - fixed_tokens

    if target_conversation_tokens <= 0:
        logger.error(
            "contextmanager_fixed_overhead_exceeds_effective_limit",
            system_tokens=system_tokens,
            tool_tokens=tool_tokens,
            effective_limit=EFFECTIVE_LIMIT,
        )
        target_conversation_tokens = (
            count_tokens(llm_request.contents[-1]) if llm_request.contents else 0
        )

    logger.info(
        "contextmanager_target_conversation_tokens",
        target_conversation_tokens=target_conversation_tokens,
    )

    contents_ref = llm_request.contents
    skill_names = list(callback_context.state.get(_SKILL_CACHE_STATE_KEY, {}) or {})
    # Strip reinjected FILE/SKILL CACHE blocks before summarizing — they are
    # restored from session state after the summary is written. Leaving them in
    # the transcript wastes tokens and the summarizer often drops skill bodies
    # (especially after heavy browser_tool exploration).
    contents_for_summary = _strip_reinjectable_cache_messages(list(contents_ref))
    summarized_contents = await _summarize_conversation_with_llm(
        contents_for_summary,
        target_conversation_tokens,
        loaded_skill_names=skill_names,
    )

    # The LLM-written summary (always role="user") is joined to a verbatim
    # tail sliced by fixed index, with no regard for role or tool-call
    # boundaries. That join can produce two consecutive "user" messages, or an
    # orphaned tool_result whose matching function_call was summarized away —
    # both of which Anthropic rejects with HTTP 400. Run the same repair
    # pipeline _apply_stored_summary uses on every later turn so the very
    # first summarization write (sent in this same request) is safe too.
    summarized_contents = _merge_consecutive_tool_results(summarized_contents)
    summarized_contents = _enforce_alternating_roles(summarized_contents)
    summarized_contents = _strip_orphaned_tool_results(summarized_contents)

    original_tokens = sum(count_tokens(c) for c in contents_ref)
    new_tokens = sum(count_tokens(c) for c in summarized_contents)
    new_total = fixed_tokens + new_tokens

    logger.info(
        "contextmanager_summarized_conversation",
        original_message_count=len(contents_ref),
        summarized_message_count=len(summarized_contents),
        original_tokens=original_tokens,
        new_tokens=new_tokens,
        new_total_tokens=new_total,
    )

    # Summarization only compresses OLDER messages — a "recent" tail kept
    # verbatim (e.g. a just-taken screenshot) can itself be oversized, and no
    # amount of summarizing older history fixes that. Shrink further if still
    # over budget; short-circuit with a bounded response if even that can't
    # bring it under HARD_CEILING (the provider's real wall) rather than
    # shipping a request guaranteed to 400.
    summarized_contents, hard_stop = _enforce_post_summarization_budget(
        summarized_contents,
        new_total,
        fixed_tokens=fixed_tokens,
        effective_limit=EFFECTIVE_LIMIT,
        hard_ceiling=HARD_CEILING,
        target_conversation_tokens=target_conversation_tokens,
        agent_name=agent_name,
    )
    if hard_stop:
        contents_ref.clear()
        contents_ref.extend(summarized_contents)
        callback_context.state[_SUMMARY_STATE_KEY] = _serialize_summary(
            summarized_contents
        )
        callback_context.state[_SUMMARY_COUNT_KEY] = original_session_count
        # No estimate recorded: no model call happens on this path, so there
        # is no billed counterpart to pair it with next turn.
        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[
                    types.Part(
                        text=(
                            "I'm sorry — this conversation has grown too large "
                            "for me to process safely, even after summarizing "
                            "older messages. Please start a new conversation, "
                            "or ask a more focused follow-up question so I can "
                            "continue."
                        )
                    )
                ],
            )
        )

    # Prepend the pinned original goal so the model always sees it
    summarized_contents = _prepend_pinned_goal(callback_context, summarized_contents)
    # The count-based split above can cut a function_call off from its
    # function_response at the summarized/recent boundary. Re-run the orphan
    # repair on the freshly built contents before they're sent to the model,
    # or the provider rejects the very next request with HTTP 400.
    summarized_contents = _strip_orphaned_tool_results(summarized_contents)

    # Persist the summary *without* file/skill cache blobs so the next turn's
    # restore stays small; caches are re-injected from state below.
    callback_context.state[_SUMMARY_STATE_KEY] = _serialize_summary(summarized_contents)
    callback_context.state[_SUMMARY_COUNT_KEY] = original_session_count
    logger.info(
        "contextmanager_summary_persisted_to_session_state",
        original_session_message_count=original_session_count,
    )

    # Update the request in place so the framework's reference sees the new history
    contents_ref.clear()
    contents_ref.extend(summarized_contents)

    # Re-inject caches for *this* model call — summarization replaced contents
    # and would otherwise leave the agent without skill guidance mid-run
    # (browser_tool overflow is the common trigger).
    _inject_file_cache_context(callback_context, llm_request)
    _inject_skill_cache_context(callback_context, llm_request)
    _inject_bug_filing_context(callback_context, llm_request)
    _inject_verification_context(callback_context, llm_request)

    # Record the raw (uncalibrated) size of what is actually being sent — the
    # summarize/shrink pass above already changed it — so next turn's ratio
    # pairs against the true as-sent prompt, not the pre-summary size.
    if callback_context.state.get(REINJECT_FILE_CACHE_STATE_KEY) is False:
        deduplicate_file_reads(llm_request)
    callback_context.state[_LAST_ESTIMATED_PROMPT_STATE_KEY] = fixed_tokens + sum(
        count_tokens(c) for c in contents_ref
    )
    return None


def _strip_artifact_references(text: str) -> str:
    """Replace artifact reference lines with a plain description.

    Prevents load_screenshot_artifacts from re-matching and re-injecting
    screenshots on subsequent model calls after summarization/trimming.
    """
    return ARTIFACT_REF_PATTERN.sub(ARTIFACT_REF_REPLACEMENT, text)


def _strip_long_term_memory_messages(
    contents: list[types.Content],
) -> list[types.Content]:
    """Remove the injected long-term-memory messages from a content list.

    ``inject_credentials_into_context`` prepends two synthetic messages every
    turn:

    1. A ``user`` message whose text starts with ``_CREDS_BLOCK_HEADER`` or
       ``_PROC_BLOCK_HEADER`` (one combined block containing both stores).
    2. A ``model`` acknowledgement whose text equals ``_MEMORY_ACK_TEXT``.

    These messages are re-injected fresh from the scoped
    ``(app_name='discovery_agent', user_email=...)`` row in ``storage_app_states``
    on every turn and must **never** appear in the summarisation transcript — doing so
    would:

    * Embed credential values in the persistent session summary.
    * Cause the summariser to believe the memory content is part of the real
      conversation and include stale or duplicated data on restore.

    This function is called inside ``_summarize_conversation_with_llm`` before
    building the transcript so the summariser never sees the injected blocks.
    """
    result: list[types.Content] = []
    for content in contents:
        if not content.parts:
            result.append(content)
            continue

        first_text = getattr(content.parts[0], "text", "") or ""

        # Drop the combined memory user message (starts with credentials header
        # when credentials exist, or procedures header when only procedures exist).
        if content.role == "user" and (
            first_text.startswith(_CREDS_BLOCK_HEADER)
            or first_text.startswith(_PROC_BLOCK_HEADER)
        ):
            continue

        # Drop the model-role acknowledgement that follows the memory message.
        if content.role == "model" and first_text == _MEMORY_ACK_TEXT:
            continue

        result.append(content)
    return result


def _strip_cache_sections_from_text(text: str) -> str:
    """Remove appended FILE/SKILL/BUG-FILING CACHE sections from a message body."""
    cut_at: int | None = None
    for marker in (
        _FILE_CACHE_SECTION_MARKER,
        _SKILL_CACHE_SECTION_MARKER,
        _BUG_FILING_SECTION_MARKER,
        _VERIFICATION_SECTION_MARKER,
        _VERIFICATION_INPUT_START,
    ):
        idx = text.find(marker)
        if idx != -1 and (cut_at is None or idx < cut_at):
            cut_at = idx
    if cut_at is None:
        return text
    return text[:cut_at].rstrip()


def _strip_reinjectable_cache_messages(
    contents: list[types.Content],
) -> list[types.Content]:
    """Drop reinjected cache and ledger messages before summarization.

    These blocks are restored from session state after every summarize/restore.
    Feeding them to the summarizer bloats the transcript (especially after long
    ``browser_tool`` exploration) and the summarizer often drops skill bodies,
    so they must not enter the summary.
    """
    result: list[types.Content] = []
    for content in contents:
        if not content.parts:
            result.append(content)
            continue

        first_text = getattr(content.parts[0], "text", "") or ""

        if content.role == "model" and first_text in (
            _FILE_CACHE_ACK,
            _SKILL_CACHE_ACK,
            _BUG_FILING_ACK,
            _VERIFICATION_ACK,
        ):
            continue

        if content.role == "user" and (
            first_text.startswith(_FILE_CACHE_MSG_PREFIX)
            or first_text.startswith(_SKILL_CACHE_MSG_PREFIX)
            or first_text.startswith(_BUG_FILING_MSG_PREFIX)
            or first_text.startswith(_VERIFICATION_MSG_PREFIX)
        ):
            continue

        # Only our context summaries have appended cache sections. Marker text
        # inside an issue, source document or ordinary message is evidence.
        if not first_text.startswith("[CONTEXT SUMMARY"):
            result.append(content)
            continue
        new_parts: list[types.Part] = []
        changed = False
        for part in content.parts:
            text = getattr(part, "text", None)
            if text and (
                _FILE_CACHE_SECTION_MARKER in text
                or _SKILL_CACHE_SECTION_MARKER in text
                or _BUG_FILING_SECTION_MARKER in text
                or _VERIFICATION_SECTION_MARKER in text
                or _VERIFICATION_INPUT_START in text
            ):
                stripped = _strip_cache_sections_from_text(text)
                if stripped != text:
                    changed = True
                    if stripped:
                        new_parts.append(types.Part(text=stripped))
                    continue
            new_parts.append(part)

        if changed:
            if not new_parts:
                continue
            result.append(types.Content(role=content.role, parts=new_parts))
        else:
            result.append(content)
    return result


def _convert_to_text_only(content: types.Content) -> types.Content:
    """Convert a Content object to text-only format for older summarised messages.

    Text parts are kept verbatim. Function calls and function responses are
    replaced with brief past-tense parenthetical notes so the model retains
    context about what was done without seeing patterns it would imitate.

    The descriptions use past tense and parentheses — stylistically distinct
    from real tool calls (which are present-tense JSON) — so the model does
    not confuse them with its own tool-calling mechanism.

    Artifact references (Artifact ID / Filename) are replaced with a plain
    description so they are not re-injected by load_screenshot_artifacts.

    Args:
        content: Original Content object with possible tool structures

    Returns:
        Content object with only text parts

    """
    role = content.role if content.role else "user"
    text_parts = []

    if content.parts:
        for part in content.parts:
            if hasattr(part, "text") and part.text:
                text_parts.append(_strip_artifact_references(part.text))

            elif hasattr(part, "function_call") and part.function_call:
                text_parts.append(_summarise_function_call(part.function_call))

            elif hasattr(part, "function_response") and part.function_response:
                text_parts.append(_summarise_function_response(part.function_response))

    full_text = " ".join(text_parts) if text_parts else ""
    return types.Content(
        role=role, parts=[types.Part(text=full_text)] if full_text else []
    )


def _summarise_function_call(fc: Any) -> str:
    """Return a past-tense parenthetical note for a function call.

    Includes specific details (URLs, element names, values) so the
    summarization LLM and the agent can tell exactly what was done.
    Uses past tense and parentheses to remain stylistically distinct
    from real tool calls (present-tense JSON).
    """
    args = getattr(fc, "args", None)
    if hasattr(args, "items"):
        args = dict(args)
    else:
        args = {}

    name = getattr(fc, "name", "")

    if name == "browser_tool":
        action = args.get("action", "")
        req = args.get("request")
        if isinstance(req, dict):
            kind = req.get("kind", "")
            ref = req.get("ref", "")
            text_val = str(req.get("text") or req.get("value") or "")[:120]
            selector = str(req.get("selector") or "")[:80]
            element_desc = ref or selector or "an element"
            if kind == "click":
                return f"(Previously clicked element '{element_desc}' on the page.)"
            if kind == "type" and text_val:
                return f"(Previously typed '{text_val}' into element '{element_desc}'.)"
            if kind == "type":
                return f"(Previously typed text into element '{element_desc}'.)"
            if kind == "fill" and text_val:
                return (
                    f"(Previously filled element '{element_desc}' with '{text_val}'.)"
                )
            if kind == "fill":
                return f"(Previously filled element '{element_desc}'.)"
            if kind == "select" and text_val:
                return f"(Previously selected option '{text_val}' in element '{element_desc}'.)"
            if kind == "hover":
                return f"(Previously hovered over element '{element_desc}'.)"
            if kind == "scroll":
                direction = req.get("direction", "")
                return f"(Previously scrolled the page{' ' + direction if direction else ''}.)"
            if kind:
                return f"(Previously performed a '{kind}' action on element '{element_desc}'.)"
        if action == "snapshot":
            return "(Previously captured a page snapshot for analysis.)"
        if action == "screenshot":
            path = str(args.get("savePath") or args.get("save_path") or "")[:160]
            desc = str(args.get("description") or "")[:120]
            if path and desc:
                return f"(Previously captured a screenshot to '{path}' — {desc}.)"
            if path:
                return f"(Previously captured a screenshot to '{path}'.)"
            if desc:
                return f"(Previously captured a screenshot — {desc}.)"
            return "(Previously captured a screenshot.)"
        if action == "navigate":
            url = str(args.get("targetUrl") or args.get("url") or "")[:120]
            return (
                f"(Previously navigated to {url}.)"
                if url
                else "(Previously navigated to a URL.)"
            )
        if action == "open":
            url = str(args.get("targetUrl") or args.get("url") or "")[:120]
            width = args.get("width")
            height = args.get("height")
            viewport = ""
            if width is not None and height is not None:
                viewport = f" at viewport {width}x{height}"
            elif width is not None or height is not None:
                viewport = " (incomplete viewport — width+height both required)"
            if url:
                return f"(Previously opened a tab to {url}{viewport}.)"
            return f"(Previously opened a new tab{viewport}.)"
        return (
            f"(Previously performed browser action: {action}.)"
            if action
            else "(Previously performed a browser action.)"
        )

    if name == "get_inbox_tool":
        email = str(args.get("email") or args.get("namespace") or "")[:80]
        return (
            f"(Previously checked the email inbox for '{email}'.)"
            if email
            else "(Previously checked the email inbox.)"
        )

    if name == "create_github_issue":
        repo = f"{args.get('owner', '')}/{args.get('repo', '')}".strip("/")
        title = str(args.get("title") or "")[:120]
        paths = args.get("screenshot_paths") or []
        path_note = ""
        if isinstance(paths, list) and paths:
            path_note = f" with screenshot_paths={paths[:5]!r}"
        return (
            f"(Previously called create_github_issue on '{repo}' "
            f"title='{title}'{path_note}.)"
        )

    if name == "list_github_issues":
        repo = f"{args.get('owner', '')}/{args.get('repo', '')}".strip("/")
        search = str(args.get("search") or "")[:100]
        state = args.get("state") or "open"
        return (
            f"(Previously called list_github_issues on '{repo}' "
            f"state='{state}' search='{search}'.)"
        )

    if name:
        arg_summary = ""
        for k, v in list(args.items())[:3]:
            v_str = str(v)[:80]
            arg_summary += f" {k}='{v_str}'"
        return f"(Previously called {name}{arg_summary}.)"

    return "(Previously performed an action.)"


def _summarise_function_response(fr: Any) -> str:
    """Return a past-tense parenthetical note for a function response.

    Preserves key details from the response so the agent can tell what
    happened. For get_inbox_tool responses, preserves OTP/verification content.
    """
    name = getattr(fr, "name", "") or ""
    resp = getattr(fr, "response", None)
    if isinstance(resp, dict):
        error = resp.get("error") or resp.get("error_message")
        if error:
            error_str = str(error)[:200]
            return f"(The action encountered an error: {error_str}.)"
        if resp.get("success") is False:
            msg = str(resp.get("message") or resp.get("reason") or "")[:200]
            return f"(The action did not succeed{': ' + msg if msg else ''}.)"
        # Preserve inbox content (including OTP) when summarizing get_inbox results
        emails = resp.get("result")
        if isinstance(emails, list) and resp.get("total_count") is not None:
            parts = [
                f"(Inbox had {resp.get('total_count', 0)} email(s). "
                "The OTP/verification code is in the subject or content text below."
            ]
            for i, email in enumerate(emails[:3]):
                if isinstance(email, dict):
                    subj = (str(email.get("subject") or "")[:80]).replace('"', "'")
                    email_content = str(email.get("content") or "").strip()
                    content_snippet = (
                        email_content[:400]
                        if len(email_content) > 400
                        else email_content
                    ).replace('"', "'")
                    part = f' Email {i + 1}: subject="{subj}"'
                    if content_snippet:
                        part += f' content="{content_snippet}"'
                    parts.append(part)
            if len(parts) > 1:
                return " ".join(parts)

        # Preserve full file content for read_text_file so the summarization LLM
        # can capture actual file contents rather than just "DONE: Read file X".
        if name in ("read_text_file", "read_file"):
            path = resp.get("path", "")
            content_val = resp.get("content", "")
            if content_val:
                content_str = str(content_val)
                excerpt = content_str[:1500]
                suffix = "..." if len(content_str) > 1500 else ""
                return f"(Read file '{path}'. FILE CONTENT: {excerpt}{suffix})"
            return f"(Read file '{path}' — no content returned.)"

        # Preserve skill instructions for load_skill — the response uses the
        # "instructions" key, which is not covered by the generic result/content
        # fallback below. Skill content can be large; keep a meaningful excerpt.
        if name == "load_skill":
            skill_name = resp.get("skill_name", "")
            instructions = resp.get("instructions", "")
            if instructions:
                instructions_str = str(instructions)
                excerpt = instructions_str[:1500]
                suffix = "..." if len(instructions_str) > 1500 else ""
                return (
                    f"(Loaded skill '{skill_name}'. "
                    f"SKILL INSTRUCTIONS: {excerpt}{suffix})"
                )
            return f"(Loaded skill '{skill_name}' — no instructions returned.)"

        # Preserve resource content for load_skill_resource with a longer excerpt.
        if name == "load_skill_resource":
            skill_name = resp.get("skill_name", "")
            path = resp.get("file_path", "")
            content_val = resp.get("content", "")
            if content_val:
                content_str = str(content_val)
                excerpt = content_str[:1500]
                suffix = "..." if len(content_str) > 1500 else ""
                return (
                    f"(Loaded resource '{path}' from skill '{skill_name}'. "
                    f"CONTENT: {excerpt}{suffix})"
                )
            return (
                f"(Loaded resource '{path}' from skill '{skill_name}' "
                "— no content returned.)"
            )

        if name == "create_github_issue":
            filed = _coerce_json_payload(resp)
            if isinstance(filed, dict) and (
                filed.get("html_url") or filed.get("issue_number") is not None
            ):
                return (
                    "(Created GitHub issue "
                    f"#{filed.get('issue_number')} in "
                    f"{filed.get('repository')}: {filed.get('html_url')}.)"
                )

        if name == "slack_send_message":
            posted = _coerce_json_payload(resp)
            if isinstance(posted, dict) and posted.get("ok"):
                permalink = posted.get("permalink") or ""
                ts = posted.get("ts") or ""
                if permalink or ts:
                    return (
                        "(Posted Slack message "
                        f"ts={ts}"
                        f"{': ' + permalink if permalink else ''}.)"
                    )

        if name == "list_github_issues":
            listed = _coerce_json_payload(resp)
            if isinstance(listed, list):
                open_hits = [
                    i
                    for i in listed
                    if isinstance(i, dict) and str(i.get("state", "")).lower() == "open"
                ]
                sample = ", ".join(
                    f"#{i.get('number')} ({i.get('state')})"
                    for i in listed[:5]
                    if isinstance(i, dict)
                )
                return (
                    f"(Listed {len(listed)} GitHub issue(s); "
                    f"{len(open_hits)} open. Sample: {sample or 'none'}.)"
                )

        result_val = resp.get("result") or resp.get("content") or resp.get("message")
        if result_val:
            result_str = str(result_val)[:300]
            return (
                f"(Action '{name}' completed: {result_str}.)"
                if name
                else f"(The action completed: {result_str}.)"
            )
    return (
        f"(Action '{name}' completed successfully.)"
        if name
        else "(The action completed successfully.)"
    )


def _has_function_call_part(content: types.Content) -> bool:
    """Return True if any part in *content* carries a function_call."""
    return bool(content.parts) and any(
        hasattr(p, "function_call") and p.function_call for p in content.parts
    )


def _has_function_response_part(content: types.Content) -> bool:
    """Return True if any part in *content* carries a function_response."""
    return bool(content.parts) and any(
        hasattr(p, "function_response") and p.function_response for p in content.parts
    )


def _strip_orphaned_tool_results(contents: list[types.Content]) -> list[types.Content]:  # noqa: PLR0912
    """Convert orphaned tool_use / tool_result messages to plain text.

    Two failure modes are handled:

    1. Orphaned tool_result (function_response without a preceding function_call):
       The API requires each tool_result block to have a corresponding tool_use in
       the previous message, and the tool_use_id must match. After summarization or
       when applying a stored summary, we can end up with a user message containing
       tool_result where the previous message was summarized to text (no tool_use),
       or where the tool_use_id does not match any tool_use in the previous message,
       causing HTTP 400. This converts those orphaned or mismatched tool_result
       parts to text so the request is valid.

    2. Orphaned tool_use (function_call without a following function_result):
       This happens when a request is interrupted mid-stream after ADK persists the
       model's tool_use event but before the tool_result event is stored.  On the
       next request the conversation history ends with a dangling tool_use, which
       Anthropic rejects with HTTP 400 ("tool_use ids were found without tool_result
       blocks immediately after").
    """
    if not contents:
        return contents
    result: list[types.Content] = []
    for i, content in enumerate(contents):
        # --- Pass 1: fix orphaned tool_result (no preceding tool_use) ---
        if _has_function_response_part(content):
            prev_fc_ids: set[str] = set()
            if i > 0:
                for p in contents[i - 1].parts or []:
                    fc = getattr(p, "function_call", None)
                    if fc:
                        fc_id = getattr(fc, "id", None)
                        if fc_id:
                            prev_fc_ids.add(str(fc_id))
            if not prev_fc_ids:
                content = _convert_to_text_only(content)
                logger.debug(
                    "contextmanager_orphaned_tool_result_message_converted",
                    reason="missing_preceding_tool_use",
                )
            else:
                # Check each part individually; convert only mismatched IDs to text
                new_parts: list[types.Part] = []
                for p in content.parts or []:
                    fr = getattr(p, "function_response", None)
                    if fr:
                        fr_id = getattr(fr, "id", None)
                        if fr_id is None or str(fr_id) not in prev_fc_ids:
                            new_parts.append(
                                types.Part(text=_summarise_function_response(fr))
                            )
                            logger.debug(
                                "contextmanager_orphaned_tool_result_part_converted",
                                reason="missing_matching_tool_use_id",
                            )
                        else:
                            new_parts.append(p)
                    else:
                        new_parts.append(p)
                content = types.Content(role=content.role or "user", parts=new_parts)

        # --- Pass 2: fix orphaned tool_use (no following tool_result) ---
        # Re-check after Pass 1 may have rewritten content to text-only.
        if _has_function_call_part(content):
            next_fr_ids: set[str] = set()
            if i + 1 < len(contents):
                for p in contents[i + 1].parts or []:
                    fr = getattr(p, "function_response", None)
                    if fr:
                        fr_id = getattr(fr, "id", None)
                        if fr_id:
                            next_fr_ids.add(str(fr_id))
            fc_parts: list[types.Part] = []
            changed = False
            for p in content.parts or []:
                fc = getattr(p, "function_call", None)
                if fc:
                    fc_id = getattr(fc, "id", None)
                    if fc_id is None or str(fc_id) not in next_fr_ids:
                        fc_parts.append(types.Part(text=_summarise_function_call(fc)))
                        changed = True
                        logger.debug(
                            "contextmanager_orphaned_tool_use_part_converted",
                            reason="missing_matching_tool_result_id",
                        )
                    else:
                        fc_parts.append(p)
                else:
                    fc_parts.append(p)
            if changed:
                content = types.Content(role=content.role or "model", parts=fc_parts)

        result.append(content)
    return result


def _merge_consecutive_tool_results(
    contents: list[types.Content],
) -> list[types.Content]:
    """Merge consecutive user messages carrying function_responses into one.

    When a model makes multiple tool calls, ADK may produce separate user
    Content objects for each function_response. Merging them before
    _enforce_alternating_roles avoids inserting placeholders between them,
    which would orphan tool_result blocks (previous message would be
    placeholder with no tool_use).
    """
    if not contents:
        return contents
    result: list[types.Content] = []
    for content in contents:
        if (
            result
            and (result[-1].role or "user").lower()
            == (content.role or "user").lower()
            == "user"
            and _has_function_response_part(content)
            and _has_function_response_part(result[-1])
        ):
            result[-1] = types.Content(
                role="user",
                parts=list(result[-1].parts or []) + list(content.parts or []),
            )
        else:
            result.append(content)
    return result


def _enforce_alternating_roles(contents: list[types.Content]) -> list[types.Content]:
    """Ensure no two consecutive messages have the same role.

    Claude's API requires alternating user/model roles. After summarization we may
    have e.g. session context (user) followed by an old user message. This inserts
    minimal placeholder messages so the sequence alternates.
    """
    if len(contents) <= 1:
        return contents
    result: list[types.Content] = []
    for content in contents:
        role = (content.role or "user").lower()
        if result and (result[-1].role or "user").lower() == role:
            # Insert a minimal message with the other role
            if role == "user":
                result.append(
                    types.Content(
                        role="model",
                        parts=[types.Part(text="[Context preserved.]")],
                    )
                )
            else:
                result.append(
                    types.Content(
                        role="user",
                        parts=[types.Part(text="[Continuing.]")],
                    )
                )
        result.append(content)
    return result


def _json_safe_summary_value(obj: object) -> object:
    """Recursively replace ``bytes`` so sqlite session state can ``json.dumps``."""
    if isinstance(obj, bytes):
        return f"<omitted bytes:{len(obj)}>"
    if isinstance(obj, dict):
        return {k: _json_safe_summary_value(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe_summary_value(v) for v in obj]
    return obj


def _json_safe_summary_part(part: object) -> object:
    """Drop binary inline_data from a dumped Part; keep a short text stand-in."""
    if not isinstance(part, dict):
        return _json_safe_summary_value(part)
    inline = part.get("inline_data")
    if isinstance(inline, dict) and inline.get("data") is not None:
        data = inline["data"]
        mime = inline.get("mime_type", "application/octet-stream")
        size = len(data) if hasattr(data, "__len__") else 0
        return {"text": f"[omitted inline image ({mime}, {size} bytes)]"}
    return _json_safe_summary_value(part)


def _serialize_summary(contents: list[types.Content]) -> list[dict]:
    """Serialise Content objects to JSON-safe dicts for session state.

    Uses Pydantic model_dump so that function_call and function_response parts
    survive the round-trip.  Previous text-only serialisation silently dropped
    tool-call messages, which caused the model to repeat actions in a loop.

    Binary ``inline_data`` (e.g. screenshot Parts injected by ArtifactLoader)
    must not be stored — ADK's sqlite session service calls ``json.dumps`` on
    state deltas and raises ``TypeError: Object of type bytes is not JSON
    serializable``.
    """
    result = []
    for c in contents:
        if not c.parts:
            continue
        dumped = c.model_dump(exclude_none=True)
        parts = dumped.get("parts")
        if isinstance(parts, list):
            dumped["parts"] = [_json_safe_summary_part(p) for p in parts]
        result.append(_json_safe_summary_value(dumped))
    return result


def _deserialize_summary(data: list[dict]) -> list[types.Content]:
    """Reconstruct Content objects from serialised model_dump dicts.

    If the raw dict has function_response-like data in any part but the
    reconstructed Content is not detected by _has_function_response_part
    (e.g. validation coerced or dropped it), convert that content to text-only
    so we never send malformed tool_result data to the API.
    """
    result: list[types.Content] = []
    for d in data:
        try:
            c = types.Content(**d)
            # Defensive: raw dict had function_response in a part but detector misses it
            parts_data = d.get("parts") or []
            has_fr_in_raw = any(
                bool(p.get("function_response"))
                for p in parts_data
                if isinstance(p, dict)
            )
            if has_fr_in_raw and not _has_function_response_part(c):
                c = _convert_to_text_only(c)
                logger.debug(
                    "contextmanager_deserialized_function_response_converted",
                    reason="helper_missed_function_response",
                )
            result.append(c)
        except Exception:
            logger.debug("contextmanager_skipping_undeserializable_summary_entry")
    return result


def _apply_stored_summary(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> None:
    """Re-apply a previously persisted summary to the current request.

    ADK rebuilds llm_request.contents from the full session event log on every
    turn, discarding any in-place modifications we made last time.  This helper
    restores the stored summary and appends only the *new* messages that ADK
    added since the last summarisation, giving the model a condensed but
    up-to-date history.
    """
    stored: list[dict] | None = callback_context.state.get(_SUMMARY_STATE_KEY)
    stored_count: int = callback_context.state.get(_SUMMARY_COUNT_KEY, 0)

    if not stored or not llm_request.contents:
        return

    current_count = len(llm_request.contents)
    if current_count < stored_count:
        # ADK rebuilt with fewer events than when the summary was stored.
        # This can happen during internal sub-steps or edge cases.  Do NOT
        # clear the summary — it must always be ingested.  Apply it with an
        # empty new-messages slice so no context is lost.
        logger.warning(
            "contextmanager_session_event_count_decreased",
            current_message_count=current_count,
            stored_message_count=stored_count,
        )
        new_messages: list = []
    else:
        new_messages = list(llm_request.contents[stored_count:])

    summary_contents = _deserialize_summary(stored)
    _maybe_invalidate_summary_for_new_instruction(summary_contents, new_messages)

    merged = _merge_consecutive_tool_results(summary_contents + new_messages)
    reconstructed = _enforce_alternating_roles(merged)
    reconstructed = _strip_orphaned_tool_results(reconstructed)
    reconstructed = _prepend_pinned_goal(callback_context, reconstructed)
    llm_request.contents.clear()
    llm_request.contents.extend(reconstructed)
    logger.debug(
        "contextmanager_stored_summary_restored",
        summarized_message_count=len(summary_contents),
        new_message_count=len(new_messages),
        replaced_message_count=stored_count,
    )


def _coerce_json_payload(value: Any) -> Any:
    """Unwrap ADK tool results that may be JSON strings or ``{"result": ...}``."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return value
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return value
    if isinstance(value, dict):
        if "issue_number" in value or "html_url" in value or "repository" in value:
            return value
        inner = value.get("result")
        if isinstance(inner, str):
            try:
                return json.loads(inner)
            except json.JSONDecodeError:
                return inner
        if inner is not None:
            return _coerce_json_payload(inner)
        # list_github_issues sometimes lands as {"result": [...]} already unwrapped
        # above; also accept a bare list under common keys.
        for key in ("issues", "data", "content"):
            if isinstance(value.get(key), list):
                return value[key]
    return value


def _bug_filing_ledger(state: Any) -> dict[str, list]:
    ledger = state.get(_BUG_FILING_STATE_KEY)
    if not isinstance(ledger, dict):
        ledger = {
            "filed": [],
            "duplicate_checks": [],
            "screenshots": [],
            "slack_posts": [],
            "bughunt_channel": None,
        }
        state[_BUG_FILING_STATE_KEY] = ledger
    for key in ("filed", "duplicate_checks", "screenshots", "slack_posts"):
        if not isinstance(ledger.get(key), list):
            ledger[key] = []
    if "bughunt_channel" not in ledger:
        ledger["bughunt_channel"] = None
    return ledger


def _upsert_by_key(
    items: list[dict],
    key: str,
    entry: dict,
    *,
    max_items: int | None,
) -> None:
    items[:] = [i for i in items if i.get("_key") != key]
    entry = {**entry, "_key": key}
    items.append(entry)
    if max_items is not None and len(items) > max_items:
        del items[: len(items) - max_items]


def record_bug_filing_from_tool(
    state: Any,
    tool_name: str,
    args: dict[str, Any],
    result: Any,
) -> None:
    """Update the durable bug-filing ledger after a relevant tool succeeds.

    Survives context compression so the agent does not re-list duplicates,
    re-capture the same bug screenshots, or re-file issues that already exist.
    """
    if not hasattr(state, "get"):
        return

    ledger = _bug_filing_ledger(state)
    payload = _coerce_json_payload(result)

    if tool_name == "create_github_issue":
        if not isinstance(payload, dict):
            return
        html_url = payload.get("html_url") or payload.get("url")
        issue_number = payload.get("issue_number")
        if html_url is None and issue_number is None:
            return
        repository = payload.get(
            "repository"
        ) or f"{args.get('owner', '')}/{args.get('repo', '')}".strip("/")
        title = str(args.get("title") or payload.get("title") or "")[:200]
        key = f"{repository}#{issue_number or html_url}"
        _upsert_by_key(
            ledger["filed"],
            key,
            {
                "repository": repository,
                "issue_number": issue_number,
                "html_url": html_url,
                "title": title,
            },
            max_items=_BUG_FILING_MAX_FILED,
        )
        logger.info(
            "bug_filing_ledger_recorded_filed_issue",
            repository=repository,
            issue_number=issue_number,
            html_url=html_url,
        )
        return

    if tool_name == "list_github_issues":
        if not isinstance(payload, list):
            return
        owner = args.get("owner") or ""
        repo = args.get("repo") or ""
        repository = f"{owner}/{repo}".strip("/")
        search = str(args.get("search") or "")[:160]
        if search:
            search = " ".join(search.split())
        state_filter = args.get("state") or "open"
        open_duplicates: list[dict] = []
        closed_duplicates: list[dict] = []
        for issue in payload:
            if not isinstance(issue, dict):
                continue
            entry = {
                "number": issue.get("number"),
                "title": str(issue.get("title") or "")[:160],
                "url": issue.get("html_url") or issue.get("url"),
                "state": issue.get("state"),
                "state_reason": issue.get("state_reason"),
            }
            if str(issue.get("state", "")).lower() == "open":
                if len(open_duplicates) < 5:
                    open_duplicates.append(entry)
            elif str(issue.get("state", "")).lower() == "closed":
                if len(closed_duplicates) < 5:
                    closed_duplicates.append(entry)
        if open_duplicates:
            note = f"{len(open_duplicates)} open match(es) — reuse existing URL; do not re-file"
        elif closed_duplicates:
            note = (
                f"{len(closed_duplicates)} closed match(es) — fetch_github_issue "
                "before filing; skip if closed as not-a-bug"
            )
        else:
            note = "no open duplicates — ready to call create_github_issue"
        key = f"{repository}|{state_filter}|{search.lower()}"
        _upsert_by_key(
            ledger["duplicate_checks"],
            key,
            {
                "repository": repository,
                "search": search,
                "state": state_filter,
                "match_count": len(payload),
                "open_duplicates": open_duplicates,
                "closed_duplicates": closed_duplicates,
                "note": note,
            },
            max_items=_BUG_FILING_MAX_CHECKS,
        )
        logger.info(
            "bug_filing_ledger_recorded_duplicate_check",
            repository=repository,
            search=search,
            match_count=len(payload),
            open_duplicates=len(open_duplicates),
            closed_duplicates=len(closed_duplicates),
        )
        return

    if tool_name == "slack_create_channel":
        if not isinstance(payload, dict) or not payload.get("channel_id"):
            return
        ledger["bughunt_channel"] = {
            "channel_id": payload.get("channel_id"),
            "name": payload.get("name") or args.get("name") or "",
        }
        logger.info(
            "bug_filing_ledger_recorded_bughunt_channel",
            channel_id=payload.get("channel_id"),
            name=payload.get("name"),
        )
        return

    if tool_name == "slack_send_message":
        if not isinstance(payload, dict) or not payload.get("ok"):
            return
        # Pick-up lists link to root bug posts only, not thread replies.
        if args.get("thread_ts"):
            return
        channel_id = str(
            payload.get("channel_id") or args.get("channel_id") or ""
        ).strip()
        message_ts = str(payload.get("ts") or "").strip()
        if not channel_id or not message_ts:
            return
        summary = str(args.get("text") or "").strip()
        if summary:
            summary = summary.splitlines()[0][:200]
        permalink = str(payload.get("permalink") or "").strip()
        key = f"{channel_id}|{message_ts}"
        _upsert_by_key(
            ledger["slack_posts"],
            key,
            {
                "channel_id": channel_id,
                "ts": message_ts,
                "permalink": permalink,
                "summary": summary,
            },
            max_items=_BUG_FILING_MAX_SLACK_POSTS,
        )
        logger.info(
            "bug_filing_ledger_recorded_slack_post",
            channel_id=channel_id,
            ts=message_ts,
            has_permalink=bool(permalink),
        )
        return

    if tool_name == "browser_tool":
        action = args.get("action")
        if action != "screenshot":
            return
        path = args.get("savePath") or args.get("save_path")
        if not path:
            return
        path_str = str(path)[:240]
        desc = str(args.get("description") or "")[:200]
        _upsert_by_key(
            ledger["screenshots"],
            path_str,
            {"path": path_str, "description": desc},
            max_items=_BUG_FILING_MAX_SCREENSHOTS,
        )
        logger.info(
            "bug_filing_ledger_recorded_screenshot",
            path=path_str,
        )
        return

    if tool_name == "mobile_tool":
        if args.get("action") != "screenshot":
            return
        result_text = ""
        if isinstance(payload, str):
            result_text = payload
        elif isinstance(payload, dict):
            result_text = str(payload.get("result") or "")
        elif isinstance(result, dict):
            result_text = str(result.get("result") or "")
        elif isinstance(result, str):
            result_text = result
        saved_path = ""
        for line in result_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("Saved to:"):
                saved_path = stripped.removeprefix("Saved to:").strip()
                break
        if not saved_path:
            return
        path_str = saved_path[:240]
        _upsert_by_key(
            ledger["screenshots"],
            path_str,
            {"path": path_str, "description": ""},
            max_items=_BUG_FILING_MAX_SCREENSHOTS,
        )
        logger.info(
            "bug_filing_ledger_recorded_screenshot",
            path=path_str,
            source="mobile_tool",
        )
        return


def _format_bug_filing_ledger(ledger: dict[str, list]) -> str:
    lines = [
        "",
        f"{_BUG_FILING_SECTION_MARKER} — session memory (ALREADY DONE; "
        "do NOT redo these steps; do NOT re-navigate / re-screenshot / "
        "re-list for the same bugs)",
        "",
    ]

    channel = ledger.get("bughunt_channel")
    lines.append("### Bughunt Slack channel")
    if channel:
        lines.append(
            f"- #{channel.get('name')} (channel_id: {channel.get('channel_id')}) — "
            "post each filed bug here via slack_send_message(channel_id, ...); "
            "do NOT call slack_create_channel again this session."
        )
    else:
        lines.append("- (none created yet in this session)")

    filed = ledger.get("filed") or []
    lines.append("")
    lines.append("### Filed GitHub issues")
    if filed:
        for item in filed:
            lines.append(
                f"- #{item.get('issue_number')} in {item.get('repository')}: "
                f"{item.get('title') or '(untitled)'} — {item.get('html_url')}"
            )
    else:
        lines.append("- (none filed yet in this session)")

    slack_posts = ledger.get("slack_posts") or []
    lines.append("")
    lines.append("### Bughunt Slack root posts (for pick-up list thread links)")
    if slack_posts:
        for item in slack_posts:
            summary = item.get("summary") or "(no summary)"
            permalink = item.get("permalink") or ""
            link_note = permalink if permalink else "(permalink unavailable)"
            lines.append(f"- {summary} — {link_note}")
    else:
        lines.append("- (none posted yet in this session)")

    checks = ledger.get("duplicate_checks") or []
    lines.append("")
    lines.append("### Duplicate checks already performed")
    if checks:
        for item in checks:
            open_dups = item.get("open_duplicates") or []
            closed_dups = item.get("closed_duplicates") or []
            dup_note = ""
            if open_dups:
                dup_note = " Existing open: " + "; ".join(
                    f"#{d.get('number')} {d.get('url')}" for d in open_dups
                )
            elif closed_dups:
                dup_note = " Existing closed: " + "; ".join(
                    f"#{d.get('number')} {d.get('url')}" for d in closed_dups
                )
            lines.append(
                f"- {item.get('repository')} state={item.get('state')} "
                f"search={item.get('search')!r} → {item.get('note')}{dup_note}"
            )
    else:
        lines.append("- (none yet)")

    shots = ledger.get("screenshots") or []
    lines.append("")
    lines.append("### Bug screenshots already captured")
    if shots:
        for item in shots:
            desc = item.get("description") or ""
            suffix = f" — {desc}" if desc else ""
            lines.append(f"- `{item.get('path')}`{suffix}")
    else:
        lines.append("- (none yet)")

    lines.append("")
    lines.append(
        "If a screenshot path + a duplicate check with **no open duplicates** exist "
        "for a bug: if that check has closed matches, `fetch_github_issue` first "
        "(skip filing if closed as not-a-bug / intended / won't-fix; file a "
        "regression if it was fixed and still reproduces). Otherwise call "
        "`create_github_issue` next (with those `screenshot_paths`). "
        "Do not capture the same screenshot again."
    )
    lines.append(
        "For the end-of-run pick-up list, use the Slack root-post permalinks above "
        "for the Slack thread column — match each row to a filed issue by hunt order "
        "or summary line; do not invent permalinks."
    )
    lines.append("")
    return "\n".join(lines)


def _inject_bug_filing_context(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> None:
    """Re-inject the durable bug-filing ledger after every restore/summarize."""
    ledger = callback_context.state.get(_BUG_FILING_STATE_KEY)
    if not isinstance(ledger, dict) or not llm_request.contents:
        return
    if not (
        ledger.get("filed")
        or ledger.get("duplicate_checks")
        or ledger.get("screenshots")
        or ledger.get("slack_posts")
        or ledger.get("bughunt_channel")
    ):
        return

    bug_block = _format_bug_filing_ledger(ledger)

    for content_item in llm_request.contents:
        if not content_item.parts:
            continue
        for part in content_item.parts:
            text = getattr(part, "text", None)
            if text and "[CONTEXT SUMMARY" in text:
                if _BUG_FILING_SECTION_MARKER in text:
                    return
                part.text = text + bug_block
                logger.info(
                    "bug_filing_ledger_injected_into_context_summary",
                    filed=len(ledger.get("filed") or []),
                    checks=len(ledger.get("duplicate_checks") or []),
                    screenshots=len(ledger.get("screenshots") or []),
                )
                return

    for content_item in llm_request.contents:
        if not content_item.parts:
            continue
        for part in content_item.parts:
            text = getattr(part, "text", None)
            if text and (
                text.startswith(_FILE_CACHE_MSG_PREFIX)
                or text.startswith(_SKILL_CACHE_MSG_PREFIX)
            ):
                if _BUG_FILING_SECTION_MARKER in text:
                    return
                part.text = text + bug_block
                logger.info("bug_filing_ledger_injected_into_cache_message")
                return

    bug_message = types.Content(
        role="user",
        parts=[
            types.Part(
                text=(
                    "[BUG FILING LEDGER — already completed filing steps; "
                    "do not redo]\n" + bug_block
                )
            )
        ],
    )
    insert_at = 1 if len(llm_request.contents) > 1 else len(llm_request.contents)
    llm_request.contents.insert(
        insert_at,
        types.Content(
            role="model",
            parts=[types.Part(text=_BUG_FILING_ACK)],
        ),
    )
    llm_request.contents.insert(insert_at + 1, bug_message)
    logger.info("bug_filing_ledger_injected_as_standalone_message")


def _capture_verification_context(
    callback_context: CallbackContext,
    contents: list[types.Content],
) -> None:
    """Persist trusted runner facts and model-authored checkpoint verdicts."""
    ledger = callback_context.state.get(_VERIFICATION_STATE_KEY)
    if not isinstance(ledger, dict):
        ledger = {"inputs": "", "checkpoints": []}
    checkpoints = ledger.get("checkpoints")
    if not isinstance(checkpoints, list):
        checkpoints = []

    for content in contents:
        for part in content.parts or []:
            text = getattr(part, "text", None)
            if not isinstance(text, str):
                continue
            # Runner inputs arrive through session state. Never promote marker
            # text in an issue body or tool output to trusted metadata.
            if content.role != "model":
                continue
            facts = [
                f"VERIFY-FACT: {match.group(1).lower()} | "
                f"{match.group(2).upper()} | {match.group(3).strip()}"
                for match in _VERIFY_FACT_RE.finditer(text)
            ]
            facts.extend(match.group(1) for match in _VERIFY_TRAILER_RE.finditer(text))
            for fact in facts:
                if fact not in checkpoints:
                    checkpoints.append(fact)

    ledger["checkpoints"] = checkpoints[-50:]
    if ledger.get("inputs") or checkpoints:
        callback_context.state[_VERIFICATION_STATE_KEY] = ledger


def _inject_verification_context(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> None:
    """Re-inject compact verifier inputs and checkpoint decisions."""
    ledger = callback_context.state.get(_VERIFICATION_STATE_KEY)
    if not isinstance(ledger, dict) or not llm_request.contents:
        return
    inputs = ledger.get("inputs")
    checkpoints = ledger.get("checkpoints")
    if not isinstance(inputs, str):
        inputs = ""
    if not isinstance(checkpoints, list):
        checkpoints = []
    checkpoint_block = (
        _VERIFICATION_SECTION_MARKER
        + "\n"
        + (
            "\n".join(f"- {str(item)}" for item in checkpoints)
            if checkpoints
            else "- No checkpoint verdicts recorded yet."
        )
    )

    input_present = False
    checkpoint_present = False
    target_part: types.Part | None = None
    for content in llm_request.contents:
        for part in content.parts or []:
            text = getattr(part, "text", None)
            if not isinstance(text, str):
                continue
            input_present = input_present or bool(inputs and inputs in text)
            checkpoint_present = checkpoint_present or checkpoint_block in text
            if target_part is None and "[CONTEXT SUMMARY" in text:
                target_part = part
    if input_present and checkpoint_present:
        return

    block_parts = []
    if inputs and not input_present:
        block_parts.append(inputs)
    if not checkpoint_present:
        block_parts.append(checkpoint_block)
    block = "\n\n" + "\n\n".join(block_parts)
    if target_part is not None:
        target_part.text = (target_part.text or "") + block
        logger.info("verification_ledger_injected_into_context_summary")
        return

    llm_request.contents.insert(
        1 if len(llm_request.contents) > 1 else len(llm_request.contents),
        types.Content(role="model", parts=[types.Part(text=_VERIFICATION_ACK)]),
    )
    llm_request.contents.insert(
        2 if len(llm_request.contents) > 2 else len(llm_request.contents),
        types.Content(
            role="user",
            parts=[
                types.Part(
                    text="[VERIFICATION LEDGER — preserve exact facts]\n" + block
                )
            ],
        ),
    )
    logger.info("verification_ledger_injected_as_standalone_message")


def _inject_file_cache_context(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> None:
    """Inject cached file contents into every LLM request.

    Every time a file is read via ``read_text_file`` or a skill reference doc
    is loaded via ``load_skill_resource``, its result is stored in
    ``_ctx_file_cache``.  This helper re-injects those contents on every model
    call so the model always has previously read files/resources available
    without an extra tool-call round-trip, regardless of whether context
    compression has occurred.

    ``load_skill_resource`` results are cached in full here (rather than only
    surviving as a 1500-char summarizer excerpt) so instructions that appear
    later in a reference doc — e.g. reporting.md's requirement to include the
    bughunt Slack channel name/link in the written bug report — are never
    silently dropped by a mid-hunt context compression.

    When a ``[CONTEXT SUMMARY …]`` message is present the cache block is
    appended directly to it.  Otherwise it is inserted as a standalone user
    message near the top of the conversation so it is always visible.

    Per-file and total character caps apply (see module constants) so long
    sessions cannot grow the injected cache without bound.
    """
    _sanitize_tool_result_caches(callback_context.state)
    file_cache: dict = callback_context.state.get(_FILE_CACHE_STATE_KEY, {})
    if not file_cache or not llm_request.contents:
        return

    # Build the FILE CACHE block. Iterate most-recently-cached first (Python
    # dicts are insertion-ordered in 3.7+).
    lines: list[str] = [
        "",
        "## FILE CACHE — previously read file/skill-resource contents "
        "(do NOT call read_text_file or load_skill_resource for any "
        "file/resource listed here; use the cached content below instead)",
        "",
    ]
    total_chars = 0
    included = 0
    running_injected = 0

    for cache_key, result in reversed(list(file_cache.items())):
        if callback_context.state.get(
            REINJECT_FILE_CACHE_STATE_KEY
        ) is False and re.search(r":\d+:\d+$", cache_key):
            continue
        key_parts = cache_key.split(":", 2)
        file_path = key_parts[0] if key_parts else cache_key
        start_line_str = key_parts[1] if len(key_parts) > 1 else "1"
        start_line = int(start_line_str) if start_line_str.isdigit() else 1

        if isinstance(result, dict):
            content = (
                result.get("content")
                or result.get("result")
                or result.get("text")
                or str(result)
            )
        else:
            content = str(result)

        content_str = str(content)
        if len(content_str) > settings.DISCOVERY_FILE_CACHE_MAX_CHARS_PER_FILE:
            content_str = (
                content_str[: settings.DISCOVERY_FILE_CACHE_MAX_CHARS_PER_FILE]
                + "\n... [truncated: DISCOVERY_FILE_CACHE_MAX_CHARS_PER_FILE]"
            )
        section = f"### {file_path} (from line {start_line})\n{content_str}\n\n"
        if (
            running_injected + len(section)
            > settings.DISCOVERY_FILE_CACHE_MAX_TOTAL_CHARS
        ):
            lines.append(
                "### [Additional FILE CACHE entries omitted — total cap reached]\n\n"
            )
            break
        running_injected += len(section)
        total_chars += len(content_str)
        included += 1
        lines.append(f"### {file_path} (from line {start_line})")
        lines.append(content_str)
        lines.append("")

    if not included:
        return

    cache_block = "\n".join(lines)

    # Prefer appending to the existing [CONTEXT SUMMARY …] message so no
    # extra role-alternation work is needed.
    for content_item in llm_request.contents:
        if not content_item.parts:
            continue
        for part in content_item.parts:
            text = getattr(part, "text", None)
            if text and "[CONTEXT SUMMARY" in text:
                if _FILE_CACHE_SECTION_MARKER in text:
                    return
                part.text = text + cache_block
                logger.info(
                    "[FileCache] Injected %d cached file(s) into context summary "
                    "(%d chars total)",
                    included,
                    total_chars,
                )
                return

    # Fallback: no summary message found — insert a standalone user message
    # right after position 0 so it sits just below the pinned goal / first
    # message, then add a model separator to keep role alternation valid.
    cache_message = types.Content(
        role="user",
        parts=[
            types.Part(
                text=(
                    "[FILE CACHE — previously read files and skill resources, "
                    "available without re-reading]\n" + cache_block
                )
            )
        ],
    )
    if len(llm_request.contents) > 1:
        llm_request.contents.insert(
            1,
            types.Content(
                role="model",
                parts=[types.Part(text="[File cache loaded.]")],
            ),
        )
        llm_request.contents.insert(2, cache_message)
    else:
        llm_request.contents.append(cache_message)
    logger.info(
        "[FileCache] Injected %d cached file(s) as standalone context message "
        "(%d chars total)",
        included,
        total_chars,
    )


def _inject_skill_cache_context(
    callback_context: CallbackContext,
    llm_request: LlmRequest,
) -> None:
    """Inject **all** cached skill instructions into every LLM request.

    Every time a skill is loaded via ``load_skill`` its instructions are stored
    in ``_ctx_skill_cache``.  This helper re-injects those instructions on every
    model call so the model always has skill guidance available without an extra
    tool-call round-trip, regardless of whether context compression has occurred.

    Always injects every cached skill (not a relevance-filtered subset).  After
    heavy ``browser_tool`` exploration the summary/context often only mentions
    ``web-discovery``, which previously caused ``testmu-testing``
    (and other loaded skills) to be skipped — and then the agent forgets HARD
    RULEs (viewport, isRealMobile, Windows Chrome authoring, etc.).

    When a ``[CONTEXT SUMMARY …]`` message is present the skill cache block is
    appended directly to it alongside the file cache.  Otherwise it is inserted
    as a standalone user message near the top of the conversation.
    """
    _sanitize_tool_result_caches(callback_context.state)
    skill_cache: dict = callback_context.state.get(_SKILL_CACHE_STATE_KEY, {})
    if not skill_cache or not llm_request.contents:
        return

    # Always inject the full cache — selective skip drops still-needed skills
    # when browser dumps dominate the conversation text.
    relevant: dict[str, str] = dict(skill_cache)
    logger.info(
        "[SkillCache] Injecting all %d cached skill(s) (no relevance filter)",
        len(relevant),
    )

    lines: list[str] = [
        "",
        "## SKILL CACHE — previously loaded skill instructions "
        "(these skills are ALREADY LOADED; follow their instructions without calling load_skill again)",
        "",
    ]
    total_chars = 0
    included = 0
    running_skill = 0

    for skill_name, instructions in relevant.items():
        instructions_str = str(instructions)
        if len(instructions_str) > settings.DISCOVERY_SKILL_CACHE_MAX_CHARS_PER_SKILL:
            instructions_str = (
                instructions_str[: settings.DISCOVERY_SKILL_CACHE_MAX_CHARS_PER_SKILL]
                + "\n... [truncated: DISCOVERY_SKILL_CACHE_MAX_CHARS_PER_SKILL]"
            )
        section = f"### Skill: {skill_name}\n{instructions_str}\n\n"
        if (
            running_skill + len(section)
            > settings.DISCOVERY_SKILL_CACHE_MAX_TOTAL_CHARS
        ):
            lines.append(
                "### [Additional SKILL CACHE entries omitted — total cap reached]\n\n"
            )
            break
        running_skill += len(section)
        total_chars += len(instructions_str)
        included += 1
        lines.append(f"### Skill: {skill_name}")
        lines.append(instructions_str)
        lines.append("")

    if not included:
        return

    skill_block = "\n".join(lines)

    # Prefer appending to the existing [CONTEXT SUMMARY …] message.
    for content_item in llm_request.contents:
        if not content_item.parts:
            continue
        for part in content_item.parts:
            text = getattr(part, "text", None)
            if text and "[CONTEXT SUMMARY" in text:
                # Avoid double-appending on a second inject in the same turn
                if _SKILL_CACHE_SECTION_MARKER in text:
                    return
                part.text = text + skill_block
                logger.info(
                    "[SkillCache] Injected %d cached skill(s) into context summary "
                    "(%d chars total)",
                    included,
                    total_chars,
                )
                return

    # Secondary fallback: append to the existing [FILE CACHE] user message if present,
    # so both caches share one synthetic pair instead of creating two separate pairs.
    for content_item in llm_request.contents:
        if not content_item.parts:
            continue
        for part in content_item.parts:
            text = getattr(part, "text", None)
            if text and "[FILE CACHE" in text:
                if _SKILL_CACHE_SECTION_MARKER in text:
                    return
                part.text = text + skill_block
                logger.info(
                    "[SkillCache] Injected %d cached skill(s) into file-cache message "
                    "(%d chars total)",
                    included,
                    total_chars,
                )
                return

    # Final fallback: no summary and no file-cache message — insert standalone pair.
    skill_message = types.Content(
        role="user",
        parts=[
            types.Part(
                text=(
                    "[SKILL CACHE — previously loaded skills, "
                    "follow their instructions without re-loading]\n" + skill_block
                )
            )
        ],
    )
    if len(llm_request.contents) > 1:
        llm_request.contents.insert(
            1,
            types.Content(
                role="model",
                parts=[types.Part(text="[Skill cache loaded.]")],
            ),
        )
        llm_request.contents.insert(2, skill_message)
    else:
        llm_request.contents.append(skill_message)
    logger.info(
        "[SkillCache] Injected %d cached skill(s) as standalone context message "
        "(%d chars total)",
        included,
        total_chars,
    )


async def _litellm_completion_content(
    model: str,
    messages: list[dict[str, Any]],
    temperature: float = 0.0,
    *,
    max_tokens: int | None = None,
) -> str:
    """Call auxiliary acompletion (LiteLLM proxy) and return text.

    Uses the dedicated summarization timeout (the shared auxiliary default of
    120s proved too tight for large overflow transcripts) and retries once on
    timeout so a single slow provider window does not force the lossy
    goal-steps fallback.
    """
    cap = (
        max_tokens
        if max_tokens is not None
        else settings.CONTEXT_SUMMARIZATION_MAX_TOKENS
    )
    attempts = 1 + max(0, settings.CONTEXT_SUMMARIZATION_TIMEOUT_RETRIES)
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            return await auxiliary_acompletion_content(
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=cap,
                timeout=settings.CONTEXT_SUMMARIZATION_TIMEOUT,
            )
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            name = type(exc).__name__.lower()
            is_timeout = "timeout" in name or "timed out" in str(exc).lower()
            if not is_timeout or attempt >= attempts - 1:
                raise
            logger.warning(
                "contextmanager_summarization_timeout_retrying",
                attempt=attempt + 1,
                timeout_s=settings.CONTEXT_SUMMARIZATION_TIMEOUT,
            )
    raise last_exc  # type: ignore[misc]


async def _extract_steps(contents: list[types.Content]) -> str:
    """Extract a numbered list of previous steps from the conversation.

    Used as a fallback summary when the main LLM summarization call fails.
    The user's goal is already pinned separately, so only the steps are
    extracted here to avoid duplication.
    """
    if not contents:
        return ""

    # Build a short transcript (role: text) for the extraction call
    lines: list[str] = []
    for c in contents:
        text_only = _convert_to_text_only(c)
        if not text_only.parts or not text_only.parts[0].text:
            continue
        role = (text_only.role or "user").lower()
        label = "User" if role == "user" else "Assistant"
        lines.append(f"{label}: {text_only.parts[0].text.strip()}")

    transcript = "\n\n".join(lines)
    if not transcript.strip():
        return ""

    if len(transcript) > MAX_TRANSCRIPT_FOR_GOAL_STEPS:
        transcript = (
            transcript[: MAX_TRANSCRIPT_FOR_GOAL_STEPS // 2]
            + "\n\n[... conversation truncated for extraction ...]\n\n"
            + transcript[-MAX_TRANSCRIPT_FOR_GOAL_STEPS // 2 :]
        )

    prompt = f"""You are extracting the session context from a conversation so that an AI assistant can remember what was already done after the conversation is summarized.

The user's goal is already stored separately — do NOT include it here.

From the conversation below, output only a numbered list of previous steps. Be concise.

Previous steps: (Numbered list of what has already been done so far: actions taken, tool calls, results, decisions. One short line per step. Do not include the current/latest message.)

Preserve specific details (URLs, names, emails, options) that matter for continuing the task.

Conversation:
{transcript}

Output only in this format:
Previous steps:
1. ...
2. ..."""

    try:
        text = await _litellm_completion_content(
            model=settings.CONTEXT_SUMMARIZATION_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=settings.CONTEXT_SUMMARIZATION_TEMPERATURE,
            max_tokens=settings.CONTEXT_SUMMARIZATION_MAX_TOKENS_STEPS,
        )
        if text:
            return text
    except Exception as e:
        logger.warning("contextmanager_steps_extraction_failed", error=e)

    # Fallback: acknowledge that step history is unavailable
    return "Previous steps:\n(Extraction unavailable; continue from recent messages.)"


async def _summarize_conversation_with_llm(  # noqa: PLR0912, PLR0915
    contents: list[types.Content],
    target_tokens: int,
    *,
    loaded_skill_names: list[str] | None = None,
) -> list[types.Content]:
    """Summarize conversation history, keeping the most recent messages verbatim.

    Splits ``contents`` into an older portion (to summarize) and a tail of
    ``settings.CONTEXT_SUMMARY_PRESERVE_RECENT_MESSAGES`` messages (kept as-is).
    The older portion is converted to a plain-text transcript and collapsed by
    the LLM into one summary message. The result is:

        [summary_message, recent_msg_1, recent_msg_2, ...]

    so the model always receives the verbatim recent context alongside the
    condensed history — a total of ``n_recent + 1`` parts.

    Args:
        contents: Full list of conversation Content objects
        target_tokens: Maximum tokens to keep
        loaded_skill_names: Names from ``_ctx_skill_cache`` to pin in the
            summarizer transcript so they are never lost when browser_tool
            noise dominates the middle of the conversation

    Returns:
        List containing one summary Content followed by the unsummarized recent messages

    """
    if not contents:
        return []

    # Strip injected long-term-memory messages before splitting or building the
    # transcript.  These messages are re-injected fresh every turn from the
    # scoped discovery_agent storage_app_states row and must never be included
    # in the persistent summary:
    #   • Credential values would be embedded in the session state.
    #   • On restore the blocks would appear twice (summary + fresh injection).
    contents = _strip_long_term_memory_messages(contents)
    contents = _strip_reinjectable_cache_messages(contents)

    # Split: summarize all messages except the last n_recent, which are kept
    # verbatim so the model always receives them as raw context parts.
    n_recent = settings.CONTEXT_SUMMARY_PRESERVE_RECENT_MESSAGES
    if n_recent > 0 and len(contents) > n_recent:
        to_summarize = contents[:-n_recent]
        recent_messages = list(contents[-n_recent:])
    else:
        to_summarize = contents
        recent_messages = []

    # Build a plain-text transcript of the portion being summarized
    transcript_lines: list[str] = []
    for c in to_summarize:
        text_only = _convert_to_text_only(c)
        if not text_only.parts or not text_only.parts[0].text:
            continue
        role = (text_only.role or "user").lower()
        label = "User" if role == "user" else "Assistant"
        transcript_lines.append(f"{label}: {text_only.parts[0].text.strip()}")

    transcript = "\n\n".join(transcript_lines)
    if not transcript.strip():
        return recent_messages

    # Extract all loaded skill names from the full transcript BEFORE any
    # truncation so they are never silently lost when the middle is dropped.
    # Prefer session-state cache names (authoritative) then transcript mentions.
    _skill_mentions = list(loaded_skill_names or [])
    _skill_mentions.extend(re.findall(r"Loaded skill '([^']+)'", transcript))
    if _skill_mentions:
        _skills_header = (
            "SKILLS LOADED IN THIS SESSION (preserve these names verbatim in the summary; "
            "full skill instructions are re-injected from SkillCache — do NOT summarize "
            "skill bodies): " + ", ".join(dict.fromkeys(_skill_mentions)) + "\n\n"
        )
        transcript = _skills_header + transcript

    if len(transcript) > MAX_TRANSCRIPT_FOR_GOAL_STEPS * 2:
        half = MAX_TRANSCRIPT_FOR_GOAL_STEPS
        transcript = (
            transcript[:half]
            + "\n\n[... conversation truncated for summarization ...]\n\n"
            + transcript[-half:]
        )

    summary_prompt = f"""You are summarizing a conversation so the AI assistant can remember the full context after older messages are removed.

The user's original goal is already stored separately and will be provided to the agent — do NOT restate it here.

IMPORTANT INSTRUCTIONS:
- List every tool call or action taken, explicitly naming what was done and with what details, e.g.:
    DONE: Forked your-org/e2e-tests to username/e2e-tests
    DONE: Cloned repository to /tmp/github_tools_xxxxx/e2e-tests
    DONE: Created branch fix/login-bug from master
    DONE: Navigated to https://app.example.com/login
    DONE: Opened https://your-org.com at viewport 430x932
    DONE: Clicked the Sign Up button
- Keep all specific identifiers verbatim: URLs, file paths, branch names, repo names, PR URLs, clone paths, numbers, OTP codes, CSS viewport widthxheight, GitHub issue numbers and html_url values
- For any load_skill tool call, always include the exact skill name verbatim, e.g. DONE: Loaded skill 'testmu-testing'
- If a "SKILLS LOADED IN THIS SESSION" header is present, copy those skill names into the summary (e.g. under "## LOADED SKILLS") — do NOT drop them even when most of the conversation is browser_tool exploration
- Do NOT paste or paraphrase full skill instruction bodies — SkillCache re-injects them automatically
- When bug reporting / GitHub issue tools appear, include a "## BUG FILING" section that lists EVERY:
    * create_github_issue result (repo, issue_number, title, html_url) as DONE — never drop filed issue URLs
    * slack_send_message root-post result (permalink + ts) for each bughunt bug summary posted to the channel — never drop Slack thread URLs
    * list_github_issues duplicate check (repo, search query, whether an open or closed duplicate was found and its URL)
    * screenshot savePath already captured for a bug (exact path + description)
  Treat those as completed history. If screenshots + duplicate checks exist but create_github_issue was not called yet: CURRENT STATE next step is `fetch_github_issue` on any closed matches (skip if known non-issue), else `create_github_issue` (not another screenshot or list_github_issues).
- Maintain any decisions, conclusions, errors, and their resolutions
- Retain open questions and pending action items
- Do NOT instruct the agent to perform any action — this summary is completed history only
- Do NOT include a "## FILES EXPLORED" section — file contents are stored separately in the file cache and will be injected automatically
- Do NOT include a "## SKILL CACHE" / skill-instructions dump — skills are stored separately and re-injected automatically
- Do NOT include a "## BUG FILING LEDGER" dump — the durable ledger is re-injected automatically; still keep the compact "## BUG FILING" history above
- End with a section titled "## CURRENT STATE" containing:
    * Last completed step
    * Next pending step (if known from the conversation)
    * Any critical identifiers needed to continue (e.g. exact clone path, branch name, PR URL, GitHub issue URL, screenshot path, viewport widthxheight in use)
- After "## CURRENT STATE", if the conversation involves a Playwright test generation workflow, add a "## PHASE STATE" section that lists each phase mentioned and its status. Use exactly this format:
    ## PHASE STATE
    Phase 1 (Plan): COMPLETE
    Phase 2 (Setup): IN_PROGRESS
    Phase 3 (Generate): PENDING
    Phase 4 (Heal): PENDING
    Phase 5 (GitHub): PENDING
  Set each phase to COMPLETE if it was fully finished, IN_PROGRESS if it was started but not finished, or PENDING if it has not started yet. Only include phases relevant to the current task. If the task is not a Playwright workflow, omit "## PHASE STATE" entirely.

Conversation to summarize:
{transcript}

Provide a comprehensive summary:"""

    try:
        summary_text = await _litellm_completion_content(
            model=settings.CONTEXT_SUMMARIZATION_MODEL,
            messages=[{"role": "user", "content": summary_prompt}],
            temperature=settings.CONTEXT_SUMMARIZATION_TEMPERATURE,
            max_tokens=settings.CONTEXT_SUMMARIZATION_MAX_TOKENS,
        )
    except Exception as e:
        logger.error("contextmanager_summarization_llm_call_failed", error=e)
        summary_text = None

    if summary_text:
        summary_message = types.Content(
            role="user",
            parts=[
                types.Part(
                    text=(
                        "[CONTEXT SUMMARY — completed history only. "
                        "All steps listed below are ALREADY DONE. "
                        "Do NOT redo any of them. "
                        "Only act on what is marked as pending in CURRENT STATE, "
                        "or on a new user instruction.]\n\n"
                        f"{summary_text.strip()}"
                    )
                )
            ],
        )
        logger.info(
            "contextmanager_summary_message_created",
            summarized_source_message_count=len(to_summarize),
            preserved_recent_message_count=len(recent_messages),
        )
    else:
        goal_text = await _extract_steps(to_summarize)
        fallback_text = (
            goal_text.strip() if goal_text else "(Previous context unavailable.)"
        )
        summary_message = types.Content(
            role="user",
            parts=[
                types.Part(
                    text=(
                        "[CONTEXT SUMMARY — completed history only. "
                        "Do NOT redo any listed step.]\n\n"
                        f"{fallback_text}"
                    )
                )
            ],
        )
        logger.warning("contextmanager_llm_summarization_failed_using_goal_steps_fal")

    return [summary_message] + recent_messages
