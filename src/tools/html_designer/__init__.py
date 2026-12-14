"""HTML designer sub-agent, exposed to selected agents as ``design_and_publish_html``.

A small ``LlmAgent`` reads ``design.md`` and turns a plain-language request into
a complete, self-contained HTML document that follows the house design system.

The ``design_and_publish_html`` function tool runs that sub-agent for *generation
only*, then publishes the result under the **parent** agent's session via
``store_html_document``.  Publishing must happen in the parent tool context:
``AgentTool`` runs the sub-agent under a throwaway in-memory session, so letting
the sub-agent publish would key artifacts by an ephemeral id that cannot
be linked back to the conversation.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from google.adk.agents import Agent
from google.adk.tools import ToolContext
from google.adk.tools.agent_tool import AgentTool

from src.config.settings import settings
from src.logging import get_logger
from src.tools.agent_html_storage import store_html_document
from src.tools.executor_client import run_sync

logger = get_logger(__name__)

_DESIGN_MD = (Path(__file__).parent / "design.md").read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _html_designer_tool() -> AgentTool:
    """Build (once) the ``AgentTool`` wrapping the HTML designer sub-agent."""
    from src.agents.factory import (  # noqa: PLC0415  (avoid import cycle at load)
        switchable_anthropic_agent_model_config,
    )

    model = switchable_anthropic_agent_model_config(
        model=settings.HTML_DESIGNER_MODEL,
        temperature=settings.HTML_DESIGNER_TEMPERATURE,
        extra_headers={},
        max_tokens=settings.ANTHROPIC_AGENT_DEFAULT_MAX_TOKENS,
    ).build()

    agent = Agent(
        name="html_designer",
        model=model,
        description="Renders a request into a styled, self-contained HTML page.",
        instruction=_DESIGN_MD,
    )
    return AgentTool(agent=agent)


def _strip_code_fence(text: str) -> str:
    """Drop a leading/trailing markdown code fence if the model added one."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    if "\n" in stripped:
        stripped = stripped.split("\n", 1)[1]
    fence = stripped.rfind("```")
    if fence != -1:
        stripped = stripped[:fence]
    return stripped.strip()


def design_and_publish_html(
    request: str, title: str, tool_context: ToolContext
) -> dict:
    """Generate a polished canvas and store it privately.

    Use this whenever a rich visual presentation beats plain text — diagrams,
    tables, charts, or formatted reports.  Describe what you want in
    ``request``; a design specialist renders it with the house design system
    and publishes it to private storage.  Return the storage path, and the
    URL when the tool includes one.

    Args:
        request: Plain-language description of the page — its purpose, the exact
                 content and data to include, and the sections or layout you
                 want.  Include the real values to display; the designer will
                 not invent data.
        title:   Short label for the page, e.g. ``"Incident timeline"``.

    Returns:
        A dict with ``success`` and either ``object_path`` (on success) or
        ``error`` (on failure).

    """
    if not isinstance(request, str) or not request.strip():
        return {"success": False, "error": "request must describe the page to build"}

    try:
        generated = run_sync(
            _html_designer_tool().run_async(
                args={"request": request}, tool_context=tool_context
            )
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("html_designer_generation_failed", error=exc)
        return {"success": False, "error": f"generation failed: {exc}"}

    html = _strip_code_fence(
        generated if isinstance(generated, str) else str(generated)
    )
    result = store_html_document(html=html, title=title, tool_context=tool_context)
    if result.get("success"):
        logger.info(
            "design_and_publish_html_ok",
            object_path=result.get("object_path"),
            url=result.get("url"),
        )
        result["message"] = f"Canvas published. View it here: {result['url']}"
    return result
