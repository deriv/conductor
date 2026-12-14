"""Callbacks for handling errors in the Business Rules Agent."""

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_response import LlmResponse
from google.genai import types

from src.callbacks.context_manager import make_handle_mcp_errors
from src.logging import get_logger
from src.utils.output_validator import is_safe_output

from ..config.settings import settings

logger = get_logger(__name__)

handle_mcp_errors = make_handle_mcp_errors(
    max_token_length=settings.MAX_TOKEN_LENGTH,
)


# =========================
# OUTPUT VALIDATION
# =========================


def validate_output(
    callback_context: CallbackContext,
    llm_response: LlmResponse,
) -> LlmResponse | None:
    """Validate LLM output and block sensitive information leaks.

    This callback runs AFTER the model generates a response.
    It checks the output for sensitive patterns (API keys, credentials, file paths, etc.)
    and blocks the response if any are detected.

    Args:
        callback_context: Context containing agent information
        llm_response: The response from the LLM

    Returns:
        Modified LlmResponse if sensitive info detected, None to allow original response

    """
    agent_name = callback_context.agent_name
    logger.info("output_validation_validating_output_for_agent", agent_name=agent_name)

    if not llm_response.content or not llm_response.content.parts:
        logger.info("output_validation_no_content_to_validate")
        return None

    response_text = ""
    for part in llm_response.content.parts:
        if hasattr(part, "text") and part.text:
            response_text += part.text

    if not response_text:
        logger.info("output_validation_no_text_content_to_validate")
        return None

    user_query = ""

    is_safe, reason = is_safe_output(response_text, user_query)

    if not is_safe:
        logger.warning("output_validation_blocked", reason=reason)

        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text="I'm sorry, I cannot share that information.")],
            )
        )

    logger.info("output_validation_allowed", reason=reason)
    return None
