"""Issue extraction sub-agent, exposed to bughunt_agent as an ``AgentTool``.

Built as a plain ``Agent`` (not via ``create_standard_agent``) because ADK's
``output_schema`` disables ALL tool use on the agent ("agent can ONLY reply and
CANNOT use any tools"), while the standard factory unconditionally injects
memory / large-file / Slack-thread tools that would violate that contract. This
agent only turns dump text into a structured list of ``Issue`` objects, so a
plain ``Agent`` — the same minimal shape used by ``html_designer`` — is the
correct choice.

Invoked only as an ``AgentTool`` by ``bughunt_agent``; it never transfers and
is never orchestrator-routable.
"""

from pathlib import Path
from typing import Any

from google.adk.agents import Agent

from src.agents.factory import switchable_anthropic_agent_model_config
from src.config.settings import settings

from ..prompts.load_prompt import load_bughunt_agent_prompt
from ..schemas.issue import IssueList

_PROMPT_PATH = Path(__file__).parent.parent / "prompts" / "issue_extraction_prompt.yaml"
_prompt = load_bughunt_agent_prompt(_PROMPT_PATH)
FINISH_REASON_STATE_KEY = "bughunt_extractor_finish_reason"


def _capture_finish_reason(callback_context: Any, llm_response: Any) -> None:
    """Expose the child model stop reason through AgentTool's forwarded state."""
    finish_reason = getattr(llm_response, "finish_reason", None)
    callback_context.state[FINISH_REASON_STATE_KEY] = getattr(
        finish_reason, "value", None
    ) or str(finish_reason or "")


def build_issue_extraction_agent(*, max_tokens: int | None = None) -> Agent:
    """Build an extractor with an explicit output budget and stop-reason capture."""
    return Agent(
        name=_prompt.agent_name,
        model=switchable_anthropic_agent_model_config(
            model=settings.BUGHUNT_AGENT_MODEL,
            temperature=settings.BUGHUNT_AGENT_TEMPERATURE,
            extra_headers=settings.BUGHUNT_AGENT_EXTRA_HEADERS,
            max_tokens=max_tokens or 128_000,
        ).build(),
        description=_prompt.agent_description,
        instruction=_prompt.agent_instruction,
        # Bare list[Issue] is a GenericAlias — LiteLLM rejects it and falls back to
        # free-form text (fences + truncated JSON). A Pydantic model is required.
        output_schema=IssueList,
        after_model_callback=_capture_finish_reason,
    )


issue_extraction_agent = build_issue_extraction_agent()
