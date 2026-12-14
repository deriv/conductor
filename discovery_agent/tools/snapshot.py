"""ADK tool for retrieving previously captured browser snapshots from the session cache."""

import time

from google.adk.tools.tool_context import ToolContext

from src.browser.snapshot_store import get_snapshot_store
from src.logging import get_logger

logger = get_logger(__name__)


def fetch_snapshot(query: str, tool_context: ToolContext, k: int = 5) -> str:
    """Retrieve previously captured page snapshots using the embedding model (MMR).

    During the planning phase the browser tool automatically indexes every
    snapshot it takes into a per-session FAISS store.  Call this tool instead
    of re-opening the browser when you need selectors or page structure for a
    URL already visited in the current session.

    The session is identified automatically from the ADK invocation context —
    no manual session_id is needed.

    Args:
        query: Natural-language description of what you are looking for,
            e.g. "login form email and password inputs", "checkout page submit
            button", "navigation menu links", or a URL fragment like
            "https://example.com/dashboard sidebar".
        tool_context: ADK tool context (injected automatically by the framework).
        k: Maximum number of snapshots to return (default 5, max 10).

    Returns:
        Formatted markdown string containing the selected snapshots,
        ordered by maximal marginal relevance (MMR) over embeddings — not
        plain similarity / semantic-search ranking.  Each result includes the URL,
        page title, snapshot format, timestamp, MMR rank, and full snapshot text.
        Returns a plain message if no snapshots are indexed for the session.

    """
    session_id: str = getattr(tool_context, "invocation_id", "") or ""
    k = min(max(1, int(k)), 10)

    store = get_snapshot_store()
    indexed = store.session_count(session_id)

    if indexed == 0:
        return (
            "No snapshots are indexed for this session yet.\n"
            "The browser tool indexes snapshots automatically — take at least one "
            "snapshot with `action: snapshot` before calling fetch_snapshot."
        )

    logger.info(
        "fetch_snapshot_called",
        session_id=session_id,
        query=query,
        k=k,
        indexed=indexed,
    )

    results = store.search(session_id=session_id, query=query, k=k)

    if not results:
        return (
            f"No snapshots matched the query: **{query}**\n\n"
            f"{indexed} snapshot(s) are indexed for this session. "
            "Try broadening your query or re-taking a snapshot of the target page."
        )

    lines: list[str] = [f"Found **{len(results)}** snapshot(s) matching: _{query}_\n"]

    for i, result in enumerate(results, start=1):
        ts = result["timestamp"]
        age_s = time.time() - ts
        if age_s < 60:
            age_str = f"{int(age_s)}s ago"
        elif age_s < 3600:
            age_str = f"{int(age_s / 60)}m ago"
        else:
            age_str = f"{int(age_s / 3600)}h ago"

        lines.append(f"## Result {i} (MMR rank: {result['mmr_rank']})")
        lines.append(f"- **URL:** {result['url'] or '(unknown)'}")
        lines.append(f"- **Title:** {result['title'] or '(unknown)'}")
        lines.append(f"- **Format:** {result['format']}")
        lines.append(f"- **Captured:** {age_str}")
        lines.append(f"- **Snapshot ID:** `{result['snapshot_id']}`")
        lines.append("")
        lines.append("```")
        lines.append(result["text"])
        lines.append("```")
        lines.append("")

    return "\n".join(lines)
