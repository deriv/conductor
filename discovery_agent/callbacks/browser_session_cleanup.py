"""After-agent callback that releases per-session browser resources.

When an ADK invocation ends, the openclaw-browser server still holds an open
``BrowserContext`` for the session profile.  This callback tears it down so
memory is freed promptly rather than waiting for process restart or browser GC.

It also clears the in-process ``SnapshotStore`` index for the invocation so
FAISS memory is released.

Design constraints
------------------
* Must never raise — a cleanup failure must not surface as an agent error.
* ``callback_context.invocation_id`` is the stable UUID for the ADK invocation.
  It is used both as the SnapshotStore session key (set by ``_index_snapshot``)
  and as the input to ``_derive_session_profile`` so the browser profile name is
  consistent across the entire invocation lifecycle.
* The HTTP call to the browser server runs synchronously so the profile is
  stopped before the next turn reuses it. Errors are swallowed because the server's
  own idle-context GC will still handle orphaned profiles.
"""

from __future__ import annotations

import httpx
from google.adk.agents.callback_context import CallbackContext
from google.genai import types

from src.browser.browser_tool import _derive_session_profile, clear_known_nav_targets
from src.browser.client import BrowserClient
from src.browser.snapshot_store import get_snapshot_store
from src.logging import get_logger

logger = get_logger(__name__)


async def cleanup_browser_session(
    callback_context: CallbackContext,
) -> types.Content | None:
    """Release browser profile and snapshot index for the finished invocation.

    Awaits teardown so the profile is stopped before the turn ends. ADK and
    ``chain_after_agent_callbacks`` already await this callback.

    Args:
        callback_context: ADK callback context for the completed invocation.

    Returns:
        Always ``None`` — cleanup does not alter agent output.

    """
    invocation_id: str = getattr(callback_context, "invocation_id", "") or ""
    if not invocation_id:
        return None

    profile = _derive_session_profile(invocation_id)
    _teardown(profile=profile, invocation_id=invocation_id)
    return None


def _teardown(profile: str, invocation_id: str) -> None:
    """Stop the browser profile and clear the snapshot index.

    Errors are swallowed so a failed cleanup never propagates to the caller.
    """
    # 1. Clear the in-process FAISS snapshot store for this invocation.
    # The key matches what _index_snapshot uses: the raw invocation_id.
    try:
        store = get_snapshot_store()
        store.clear_session(invocation_id)
        logger.info(
            "browser_snapshot_store_cleared",
            invocation_id=invocation_id,
            profile=profile,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "browser_snapshot_store_clear_failed",
            invocation_id=invocation_id,
            error=str(exc),
        )

    # 1b. Clear the discovered-hyperlink allowlist used to reject hallucinated
    # `navigate` targets (see _require_known_nav_target in browser_tool.py).
    try:
        clear_known_nav_targets(invocation_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "browser_known_nav_targets_clear_failed",
            invocation_id=invocation_id,
            error=str(exc),
        )

    # 2. Stop the BrowserContext on the openclaw-browser server.
    client = BrowserClient()
    try:
        client.stop(profile)
        logger.info(
            "browser_profile_stopped",
            profile=profile,
            invocation_id=invocation_id,
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            # No BrowserContext was ever created for this profile — the
            # invocation never called a browser tool this turn (or the
            # server's own idle-context GC already reclaimed it). Nothing to
            # clean up; not a failure worth surfacing at warning level.
            logger.debug(
                "browser_profile_stop_noop_not_found",
                profile=profile,
                invocation_id=invocation_id,
            )
        else:
            logger.warning(
                "browser_profile_stop_failed",
                profile=profile,
                invocation_id=invocation_id,
                error=str(exc),
            )
    except Exception as exc:  # noqa: BLE001
        # The server's GC will clean up orphaned contexts; this is best-effort.
        logger.warning(
            "browser_profile_stop_failed",
            profile=profile,
            invocation_id=invocation_id,
            error=str(exc),
        )
    finally:
        client.close()
