"""Classify whether a Slack channel message is relevant to Conductor agents."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

import instructor
from pydantic import BaseModel, Field, ValidationError, field_validator

from src.config.agent_registry import build_classify_roster
from src.config.settings import settings
from src.llm.auxiliary_completion import _litellm_model_for_auxiliary
from src.logging import get_logger

logger = get_logger(__name__)

Action = Literal["ignore", "suggest", "reply"]


def _build_classify_system() -> str:
    """Build the classifier system prompt from the central agent registry.

    Pulling descriptions from ``src.config.agent_registry`` ensures the classifier
    always reflects the current agent roster without manual edits here.
    """
    roster = build_classify_roster()
    return f"""You are a routing gate for Conductor, an internal engineering AI platform.
Given a Slack message from a watched channel, decide whether Conductor should respond.

Conductor has a team of specialized agents — only respond when the message clearly asks for
engineering help that matches one of the agent specializations listed below.

{roster}

Default to action "ignore". Only use "suggest" or "reply" when the message clearly asks for
engineering help that matches one of the agent specializations above.

Always ignore: casual chat, standups, thanks, emoji-only, social messages, off-topic questions,
messages that do not need an engineering assistant.

Use "reply" only when the user clearly needs a substantive engineering answer (not just a pointer).
Use "suggest" for lighter recommendations (which agent might help, what to ask).
Keep user_visible_one_liner under 200 characters. Leave it empty when action is ignore."""


_CLASSIFY_SYSTEM = _build_classify_system()


class ProactiveAction(StrEnum):
    """Classifier routing decision."""

    ignore = "ignore"
    suggest = "suggest"
    reply = "reply"


class ProactiveClassifySchema(BaseModel):
    """Structured output from the proactive relevance classifier (Instructor)."""

    action: ProactiveAction
    confidence: float = Field(ge=0.0, le=1.0)
    summary: str = Field(default="", max_length=500)
    user_visible_one_liner: str = Field(default="", max_length=500)

    @field_validator("summary", "user_visible_one_liner", mode="before")
    @classmethod
    def _coerce_str(cls, value: object) -> str:
        return str(value or "").strip()


@dataclass(frozen=True, slots=True)
class ProactiveClassifyResult:
    """Parsed classification outcome."""

    action: Action
    confidence: float
    summary: str
    user_visible_one_liner: str


def _ignore_result() -> ProactiveClassifyResult:
    return ProactiveClassifyResult(
        action="ignore",
        confidence=0.0,
        summary="",
        user_visible_one_liner="",
    )


def _from_schema(schema: ProactiveClassifySchema) -> ProactiveClassifyResult:
    one_liner = (
        "" if schema.action == ProactiveAction.ignore else schema.user_visible_one_liner
    )
    return ProactiveClassifyResult(
        action=schema.action.value,  # type: ignore[assignment]
        confidence=schema.confidence,
        summary=schema.summary,
        user_visible_one_liner=one_liner,
    )


def proactive_classify_from_api_payload(
    data: dict[str, Any],
) -> ProactiveClassifyResult:
    """Build a result from the internal HTTP API JSON body."""
    try:
        schema = ProactiveClassifySchema.model_validate(data)
    except ValidationError:
        logger.warning("proactive_classify_invalid_api_payload")
        return _ignore_result()
    return _from_schema(schema)


def _classify_with_instructor(
    *,
    user_content: str,
) -> ProactiveClassifyResult:
    """Call the LLM via Instructor with a Pydantic response model."""
    messages = [
        {"role": "system", "content": _CLASSIFY_SYSTEM},
        {"role": "user", "content": user_content},
    ]
    max_tokens = 512
    temperature = 0.0
    timeout = 60.0

    try:
        from src.llm.tracked_completion import tracked_completion

        def _completion_with_ledger(**kwargs: Any) -> Any:
            return tracked_completion(
                origin="proactive_classify",
                cost_source="slack",
                entrypoint="slack_proactive_classify",
                app_name="slack_proactive",
                person="Unattributed",
                **kwargs,
            )

        client = instructor.from_litellm(_completion_with_ledger)
        litellm_model = _litellm_model_for_auxiliary(
            settings.SLACK_PROACTIVE_CLASSIFY_MODEL
        )
        kwargs: dict[str, Any] = {
            "model": litellm_model,
            "messages": messages,
            "response_model": ProactiveClassifySchema,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "timeout": timeout,
            "max_retries": 2,
        }
        base = settings.OPENAI_BASE_URL
        if base:
            kwargs["api_base"] = base
        if settings.OPENAI_API_KEY:
            kwargs["api_key"] = settings.OPENAI_API_KEY
        cf_headers = settings.litellm_cloudflare_headers
        if cf_headers:
            kwargs["extra_headers"] = cf_headers
        schema = client.chat.completions.create(**kwargs)
    except Exception as exc:
        logger.warning("proactive_classify_instructor_failed", error=exc)
        return _ignore_result()

    return _from_schema(schema)


def classify_slack_message(
    message_text: str,
    *,
    is_thread_reply: bool = False,
) -> ProactiveClassifyResult:
    """Run a short LLM completion to classify message relevance."""
    text = message_text or ""
    thread_note = (
        "This is a reply inside an existing thread."
        if is_thread_reply
        else "This is a new top-level channel message."
    )
    user_content = f"{thread_note}\n\nMessage:\n{text}"
    return _classify_with_instructor(user_content=user_content)
