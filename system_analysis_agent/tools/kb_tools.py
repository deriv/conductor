"""Agent-callable tools for querying the Incident Knowledge Base.

Each tool is bound to a list of ``SupabaseIncidentKBStorage`` instances
(one per branch) via :func:`build_kb_tools`. All tools accept an optional
``branch`` argument; when omitted they query the first configured branch.

Tool names are prefixed with the storage domain so each agent sees names
that match its own context (e.g. ``orders_kb_search``, ``core_kb_search``).
"""

from __future__ import annotations

from typing import Any

from src.logging import get_logger

from ..storage import SupabaseIncidentKBStorage

logger = get_logger(__name__)


def _resolve_storage(
    storages: list[SupabaseIncidentKBStorage],
    branch: str | None,
) -> SupabaseIncidentKBStorage:
    """Return the storage instance for *branch*, falling back to the first."""
    if branch:
        for s in storages:
            if s.branch == branch:
                return s
        logger.warning(
            "incident_kb_branch_not_found_using_default",
            requested=branch,
            available=[s.branch for s in storages],
        )
    return storages[0]


def build_kb_tools(storages: list[SupabaseIncidentKBStorage]) -> list[Any]:
    """Build and return the four KB tool functions bound to *storages*.

    Tool names are prefixed with the domain of the first storage instance so
    each agent exposes domain-scoped names, e.g. ``orders_kb_search`` rather
    than the generic ``core_kb_search``.  For ``domain="core"`` (the original
    usage) the names remain ``core_kb_*``, preserving backward compatibility.

    Args:
        storages: One ``SupabaseIncidentKBStorage`` per configured branch.
                  Must contain at least one entry.

    Returns:
        List of four ADK-compatible tool functions with domain-prefixed names.

    """
    if not storages:
        raise ValueError("build_kb_tools requires at least one storage instance")

    domain = storages[0].domain
    available_branches = [s.branch for s in storages]

    def kb_search(
        query: str,
        branch: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Search the {domain} knowledge base for workflows matching a query.

        Performs full-text search across all indexed workflow files
        (nodes.json, triggers.json, inputs.json, output.json, meta.json)
        and flow-id-to-label mappings for the specified branch.

        Args:
            query: Search terms, e.g. "validate signup" or "partner portal".
            branch: Branch to search. One of: {branches}.
                    Defaults to the first configured branch when omitted.
            limit: Maximum number of results to return (1-100). Default 10.

        Returns:
            Dictionary with ``results`` (list of matching files with content)
            and ``total_count``.

        """
        storage = _resolve_storage(storages, branch)
        rows, total = storage.search(query, limit=limit)
        return {
            "domain": storage.domain,
            "branch": storage.branch,
            "query": query,
            "total_count": total,
            "results": rows,
        }

    def kb_list_workflows(branch: str | None = None) -> dict[str, Any]:
        """List all indexed workflow names in the {domain} knowledge base.

        Returns the human-readable workflow folder names for the specified
        branch. Use these names with ``{domain}_kb_get_file`` to fetch
        specific files.

        Args:
            branch: Branch to list. One of: {branches}.
                    Defaults to the first configured branch when omitted.

        Returns:
            Dictionary with ``workflows`` list and ``branch``.

        """
        storage = _resolve_storage(storages, branch)
        workflows = storage.list_workflows()
        return {
            "domain": storage.domain,
            "branch": storage.branch,
            "workflow_count": len(workflows),
            "workflows": workflows,
        }

    def kb_get_file(file_path: str, branch: str | None = None) -> dict[str, Any]:
        """Fetch the full content of a specific file from the {domain} knowledge base.

        Use this to read any indexed workflow file in detail.
        Common file_path patterns:
          - ``workflows/<name>/nodes.json``     — full node graph and inline scripts
          - ``workflows/<name>/triggers.json``  — HTTP endpoint and trigger config
          - ``workflows/<name>/inputs.json``    — input schema
          - ``workflows/<name>/output.json``    — output schema
          - ``workflows/<name>/meta.json``      — workflow name and node labels
          - ``flow-id-to-label/<id>.txt``       — flow ID to label mapping
          - ``README.md``                       — repo overview

        Args:
            file_path: Full path within the repo, e.g.
                       ``"workflows/validate-TY1j/nodes.json"``.
            branch: Branch to read from. One of: {branches}.
                    Defaults to the first configured branch when omitted.

        Returns:
            Dictionary with ``file_path``, ``workflow_name``, ``content``, and
            ``source_sha``, or ``{"error": "..."}`` if the file is not indexed.

        """
        storage = _resolve_storage(storages, branch)
        row = storage.get_file(file_path)
        if row is None:
            return {
                "error": f"File not found in index: {file_path} (branch={storage.branch})",
                "hint": (
                    f"Use {domain}_kb_search or {domain}_kb_list_workflows "
                    "to find valid paths."
                ),
            }
        return {"domain": storage.domain, "branch": storage.branch, **row}

    def kb_stats() -> dict[str, Any]:
        """Return row counts for the {domain} knowledge base across all configured branches.

        Use this to verify the index is populated before running searches.

        Returns:
            Dictionary with per-branch row counts and available branch names.

        """
        results = [s.stats() for s in storages]
        return {
            "available_branches": available_branches,
            "branches": results,
        }

    # Rename functions to be domain-prefixed so ADK registers the correct tool
    # names (e.g. ``orders_kb_search`` instead of the bare ``kb_search``).
    _tool_map = {
        kb_search: f"{domain}_kb_search",
        kb_list_workflows: f"{domain}_kb_list_workflows",
        kb_get_file: f"{domain}_kb_get_file",
        kb_stats: f"{domain}_kb_stats",
    }
    for fn, name in _tool_map.items():
        fn.__name__ = name
        fn.__qualname__ = name

    # Inject domain and available branches into docstrings for LLM clarity.
    branch_hint = ", ".join(f'"{b}"' for b in available_branches)
    for fn in (kb_search, kb_list_workflows, kb_get_file, kb_stats):
        if fn.__doc__:
            fn.__doc__ = fn.__doc__.replace("{domain}", domain).replace(
                "{branches}", branch_hint
            )

    return [kb_search, kb_list_workflows, kb_get_file, kb_stats]
