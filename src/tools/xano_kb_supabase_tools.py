"""Bound ``xano_files`` KB tools for the default Xano source repository.

Implementation lives in :mod:`src.tools.xano_files_kb`. This module only
closes over ``settings.XANO_DEFAULT_SOURCE_REPO`` (an alias from
``XANO_SERVICE_REPOS`` or a full allowlisted ``owner/repo``) so agents using
the ``xano_*`` tools cannot query another repository. When the setting is
empty the tools are stubs that report the KB is not configured.

Used by:
* ``src.tools.bundles.supabase_xano_kb_bundle``
"""

from __future__ import annotations

from typing import Any

from src.config.settings import settings
from src.logging import get_logger
from src.tools.xano_files_kb import bind_xano_kb_tools

logger = get_logger(__name__)


def _build_tools() -> list[Any]:
    try:
        return bind_xano_kb_tools(
            settings.XANO_DEFAULT_SOURCE_REPO,
            prefix="xano",
            max_limit=settings.XANO_SEARCH_MAX_LIMIT,
        )
    except ValueError as exc:
        # Misconfigured default repo: keep the agent importable with stubs.
        logger.warning("xano_default_source_repo_invalid", error=str(exc))
        return bind_xano_kb_tools("", prefix="xano")


TOOLS: list[Any] = _build_tools()
xano_search, xano_list_files, xano_get_file, xano_find_callers, xano_stats = TOOLS
