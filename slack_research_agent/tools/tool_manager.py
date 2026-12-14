"""Tool manager for the read-only Slack research agent."""

from src.config.settings import settings
from src.logging import get_logger
from src.tools.slack_toolkit import PHASE1_READONLY_TOOLS, PHASE2_READONLY_TOOLS

logger = get_logger(__name__)


def get_agent_tools() -> list:
    """Return the read-only Slack toolkit for the research agent.

    Phase 1 read tools are always included. Phase 2 read tools (reactions read,
    emoji search, canvas read) are added only when
    ``settings.SLACK_EXTENDED_SCOPES_ENABLED`` confirms the extended OAuth
    scopes are live — mirroring the gate in ``slack_orchestrator``.

    ``fetch_slack_thread`` is injected by the factory
    (``include_slack_thread_block``), so it is intentionally not repeated here.
    """
    tools = list(PHASE1_READONLY_TOOLS)
    if settings.SLACK_EXTENDED_SCOPES_ENABLED:
        tools += PHASE2_READONLY_TOOLS

    try:
        logger.info(
            "registering_tools",
            len=len(tools),
            tool_names=[
                getattr(tool, "name", None)
                or getattr(tool, "__name__", None)
                or type(tool).__name__
                for tool in tools
            ],
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("could_not_log_tool_names", error=e)

    return tools
