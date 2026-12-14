"""ADK plugin that records every model turn into llm_usage_events."""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from src.cost.attribution import (
    COST_ATTRIBUTION_STATE_KEY,
    classify_cost_source,
    extract_model_name,
    extract_token_counts,
    github_repository_slug_in_text,
    job_id_from_user_id,
    repository_slug_from_tool_args,
    stamp_session_domain,
    stamp_session_repository,
)
from src.cost.domains import first_url_host, github_repo_from_text
from src.cost.ledger import make_external_id, record_llm_usage_event_async
from src.logging import get_logger

logger = get_logger(__name__)

_CLONE_TOOL_NAME = "clone_repository"


def _session_attrs(callback_context: CallbackContext) -> dict[str, str | None]:
    state = getattr(callback_context, "state", None)
    attrs: dict[str, str | None] = {}
    if state is None:
        return attrs
    try:
        raw = state.get(COST_ATTRIBUTION_STATE_KEY)
    except Exception:  # noqa: BLE001
        raw = None
    if isinstance(raw, dict):
        for key in (
            "cost_source",
            "entrypoint",
            "workflow",
            "actor_id",
            "actor_label",
            "repository",
            "domain",
        ):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                attrs[key] = value.strip()
    return attrs


def _clone_failed(result: object) -> bool:
    if result is None:
        return True
    if isinstance(result, dict):
        error = result.get("error")
        if error:
            return True
        status = result.get("status")
        if isinstance(status, str) and status.lower() in {"error", "failed"}:
            return True
        return False
    if isinstance(result, str):
        lowered = result.lower()
        return lowered.startswith(("error", "failed", "exception")) or (
            "failed to clone" in lowered
        )
    return False


def _session_has_repository(state: Any) -> bool:
    if state is None:
        return False
    try:
        raw = state.get(COST_ATTRIBUTION_STATE_KEY)
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(raw, dict):
        return False
    value = raw.get("repository")
    return isinstance(value, str) and bool(value.strip())


def _user_texts(llm_request: LlmRequest | None) -> list[str]:
    texts: list[str] = []
    if llm_request is None:
        return texts
    for content in getattr(llm_request, "contents", None) or []:
        if getattr(content, "role", None) != "user":
            continue
        for part in getattr(content, "parts", None) or []:
            text = getattr(part, "text", None)
            if isinstance(text, str) and text.strip():
                texts.append(text)
    return texts


def _user_message_text(callback_context: Any) -> str:
    """Best-effort plain text of the current user message (never raises)."""
    with suppress(Exception):
        content = getattr(callback_context, "user_content", None)
        if content is None:
            invocation = getattr(callback_context, "_invocation_context", None)
            content = getattr(invocation, "user_content", None) if invocation else None
        parts = getattr(content, "parts", None) or []
        texts = [getattr(part, "text", None) for part in parts]
        return "\n".join(t for t in texts if isinstance(t, str) and t.strip())
    return ""


def _maybe_stamp_target_from_user_text(
    callback_context: Any, attrs: dict[str, str | None]
) -> None:
    """Recover the run target from the user message when nothing was seeded.

    Slack/ad-hoc sessions are created without a URL; the first usable site
    link in the message becomes the session domain (a GitHub link becomes the
    repository instead). Stamped onto session state so later turns inherit it
    and re-stamping works when the conversation hops sites.
    """
    text = _user_message_text(callback_context)
    if not text:
        return
    state = getattr(callback_context, "state", None)
    domain = first_url_host(text)
    if domain:
        stamp_session_domain(state, domain)
        attrs["domain"] = domain
        return
    repo = github_repo_from_text(text)
    if repo:
        stamp_session_repository(state, repo)
        attrs["repository"] = repo


async def record_adk_turn_usage(
    callback_context: CallbackContext,
    llm_response: LlmResponse,
) -> None:
    """Shared ADK after-model ledger write (idempotent with plugin + callback).

    Must be awaited so the upsert finishes before the turn continues.
    """
    usage = getattr(llm_response, "usage_metadata", None)
    tokens = extract_token_counts(usage)
    if sum(tokens.values()) <= 0:
        return

    invocation = getattr(callback_context, "invocation_id", None) or getattr(
        callback_context, "_invocation_id", None
    )
    session = getattr(callback_context, "session", None)
    session_id = getattr(session, "id", None) or getattr(
        callback_context, "session_id", None
    )
    user_id = getattr(session, "user_id", None) or getattr(
        callback_context, "user_id", None
    )
    app_name = getattr(session, "app_name", None) or getattr(
        callback_context, "agent_name", None
    )
    agent_name = getattr(callback_context, "agent_name", None) or "unknown"
    model = extract_model_name(callback_context, llm_response)
    # Keep provider-prefixed ids when present on the response.
    for candidate in (
        getattr(llm_response, "model", None),
        getattr(llm_response, "model_version", None),
    ):
        if candidate and str(candidate).strip():
            model = str(candidate).strip()
            break

    attrs = _session_attrs(callback_context)
    if not attrs.get("domain") and not attrs.get("repository"):
        _maybe_stamp_target_from_user_text(callback_context, attrs)
    cost_source = classify_cost_source(
        user_id=str(user_id) if user_id else None,
        entrypoint=attrs.get("entrypoint"),
        cost_source=attrs.get("cost_source"),
    )
    person = attrs.get("actor_label") or attrs.get("actor_id")
    if not person and isinstance(user_id, str):
        if user_id.startswith("github-actions-"):
            person = user_id[len("github-actions-") :] or "Unattributed"
        elif "@" in user_id:
            person = user_id
        elif user_id.startswith("cron:"):
            person = "cron"
        elif user_id.startswith("ci-browser-job-"):
            person = "ci-browser"
        else:
            person = "Unattributed"

    external_id = make_external_id(
        session_id or "nosession",
        invocation or "noinv",
        agent_name,
        model,
        tokens["input_tokens"],
        tokens["cached_input_tokens"],
        tokens["cache_write_tokens"],
        tokens["output_tokens"],
    )
    await record_llm_usage_event_async(
        origin="adk",
        external_id=external_id,
        model=model,
        input_tokens=tokens["input_tokens"],
        cached_input_tokens=tokens["cached_input_tokens"],
        cache_write_tokens=tokens["cache_write_tokens"],
        output_tokens=tokens["output_tokens"],
        app_name=str(app_name) if app_name else None,
        session_id=str(session_id) if session_id else None,
        user_email=str(user_id) if user_id else None,
        person=person,
        cost_source=cost_source,
        workflow=attrs.get("workflow"),
        job_id=job_id_from_user_id(str(user_id) if user_id else None),
        entrypoint=attrs.get("entrypoint") or "adk",
        repository=attrs.get("repository"),
        domain=attrs.get("domain"),
    )


class LlmUsageLedgerPlugin(BasePlugin):
    """Persist ADK model-turn usage even when agent callbacks omit cost tracking."""

    def __init__(self) -> None:
        super().__init__(name="llm_usage_ledger")

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        try:
            state = getattr(callback_context, "state", None)
            if _session_has_repository(state):
                return None
            for text in _user_texts(llm_request):
                slug = github_repository_slug_in_text(text)
                if slug:
                    stamp_session_repository(state, slug)
                    break
        except Exception as exc:  # noqa: BLE001 — fail open
            logger.warning("llm_usage_ledger_link_stamp_failed", error=str(exc))
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        try:
            await record_adk_turn_usage(callback_context, llm_response)
        except Exception as exc:  # noqa: BLE001 — fail open
            logger.warning("llm_usage_ledger_plugin_failed", error=str(exc))
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: Any,
    ) -> dict | None:
        try:
            if getattr(tool, "name", None) == _CLONE_TOOL_NAME and _clone_failed(
                result
            ):
                return None
            repo_arg = repository_slug_from_tool_args(tool_args)
            if not repo_arg:
                return None
            stamp_session_repository(tool_context.state, repo_arg)
        except Exception as exc:  # noqa: BLE001 — fail open
            logger.warning("llm_usage_ledger_repo_stamp_failed", error=str(exc))
        return None
