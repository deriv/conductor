"""Return completed CI analytics to Discovery within the same invocation."""

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_response import LlmResponse
from google.genai import types


def return_analysis_to_ci_parent(
    callback_context: CallbackContext, llm_response: LlmResponse
) -> LlmResponse | None:
    """Preserve the analyst report and route back before the turn can end.

    Interactive analytics intentionally waits for a follow-up. CI must resume
    browser verification immediately. A transfer on the completed model response
    is handled by ADK's normal tool/transfer flow; an after-agent event is too late.
    """
    content = llm_response.content
    if llm_response.partial or llm_response.error_code or not content:
        return None
    parts = content.parts or []
    if any(part.function_call for part in parts):
        return None
    if not any(part.text and not part.thought for part in parts):
        return None
    agent = callback_context._invocation_context.agent
    if not agent.parent_agent:
        return None
    response = llm_response.model_copy(deep=True)
    response.content.parts.append(
        types.Part(
            function_call=types.FunctionCall(
                name="transfer_to_agent", args={"agent_name": agent.parent_agent.name}
            )
        )
    )
    return response
