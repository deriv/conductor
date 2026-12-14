"""Safe, bounded read/write/list/search tools over the per-session workspace.

Agents use the per-session executor workspace as an intermediary store for large
intermediate data (a code-editor-style scratchpad), rather than round-tripping
big payloads through the model. These tools wrap the code-executor ``/files/*``
endpoints (via :func:`call_executor_file_op`) with:

- **Path safety:** every path is confined under the bound session workspace root;
  ``..`` traversal and out-of-workspace absolute paths are refused before any
  network call.
- **Bounds:** reads are size-capped and paginated (offset/limit over lines);
  listings and searches are count-capped.
- **Executor-only writes:** all writes go through the executor file-op path, never
  the read-only adk-server root filesystem.

When no session workspace is bound (background/cron/CLI runs), the tools return a
clear ``no_session_workspace`` error rather than touching any local path.
"""

from __future__ import annotations

import os
from typing import Any

from src.config.settings import settings
from src.logging import get_logger
from src.tools.executor_client import call_executor_file_op
from src.utils.session_workspace import current_session_name, current_session_workspace

logger = get_logger(__name__)


def _no_workspace() -> dict[str, Any]:
    return {
        "error": "no_session_workspace",
        "detail": (
            "No per-session workspace is bound in this context, so workspace "
            "files are unavailable here."
        ),
    }


def _resolve_in_workspace(relative_path: str) -> tuple[str, str] | dict[str, Any]:
    """Resolve *relative_path* under the session workspace root, safely.

    Returns ``(session_name, absolute_path)`` on success, or an ``{"error": ...}``
    dict when there is no workspace or the path escapes it.
    """
    ws_root = current_session_workspace()
    session_name = current_session_name()
    if not ws_root or not session_name:
        return _no_workspace()

    raw = (relative_path or "").strip()
    if not raw:
        return {"error": "path is required."}

    # Reject absolute paths and any traversal outside the workspace. We normalise
    # the joined path and require it to stay within ws_root.
    candidate = raw
    if os.path.isabs(candidate):
        # Allow an absolute path only if it is already inside the workspace root.
        abs_path = os.path.normpath(candidate)
    else:
        abs_path = os.path.normpath(os.path.join(ws_root, candidate))

    ws_norm = os.path.normpath(ws_root)
    if abs_path != ws_norm and not abs_path.startswith(ws_norm + os.sep):
        return {
            "error": "path_escapes_workspace",
            "detail": "Path must stay within the session workspace.",
        }
    return session_name, abs_path


def write_workspace_file(path: str, content: str) -> dict[str, Any]:
    """Write ``content`` to a file at ``path`` inside the session workspace.

    ``path`` is relative to the workspace root. Parent directories are created.
    Returns ``{"success": True, "path": ...}`` or ``{"error": ...}``.
    """
    resolved = _resolve_in_workspace(path)
    if isinstance(resolved, dict):
        return resolved
    session_name, abs_path = resolved

    max_bytes = settings.WORKSPACE_FILE_MAX_BYTES
    if content is not None and len(content.encode("utf-8")) > max_bytes:
        return {
            "error": "content_too_large",
            "detail": f"Content exceeds the {max_bytes}-byte workspace write cap.",
        }

    result = call_executor_file_op(
        "write",
        {"session_name": session_name, "path": abs_path, "content": content or ""},
    )
    if "error" in result:
        return {"error": result["error"]}
    return {"success": True, "path": abs_path}


def read_workspace_file(path: str, offset: int = 0, limit: int = 0) -> dict[str, Any]:
    """Read a workspace file, optionally a bounded window of lines.

    Args:
        path: Path relative to the workspace root.
        offset: Zero-based first line to return (line pagination).
        limit: Max lines to return; ``0`` uses the configured default cap.

    Returns:
        ``{"path", "content", "line_offset", "line_count", "total_lines",
        "truncated"}`` or ``{"error": ...}``.

    """
    resolved = _resolve_in_workspace(path)
    if isinstance(resolved, dict):
        return resolved
    session_name, abs_path = resolved

    result = call_executor_file_op(
        "read", {"session_name": session_name, "path": abs_path}
    )
    if "error" in result:
        return {"error": result["error"]}

    content = result.get("content") or ""
    lines = content.splitlines()
    total = len(lines)

    try:
        start = max(0, int(offset))
    except (TypeError, ValueError):
        start = 0
    default_lines = settings.WORKSPACE_FILE_READ_MAX_LINES
    try:
        page = int(limit)
    except (TypeError, ValueError):
        page = 0
    if page <= 0:
        page = default_lines
    page = min(page, default_lines)

    window = lines[start : start + page]
    body = "\n".join(window)
    max_bytes = settings.WORKSPACE_FILE_MAX_BYTES
    truncated_bytes = False
    if len(body.encode("utf-8")) > max_bytes:
        body = body.encode("utf-8")[:max_bytes].decode("utf-8", "ignore")
        truncated_bytes = True

    return {
        "path": abs_path,
        "content": body,
        "line_offset": start,
        "line_count": len(window),
        "total_lines": total,
        "truncated": bool(start + page < total) or truncated_bytes,
    }


def list_workspace_dir(path: str = "") -> dict[str, Any]:
    """List entries in a workspace directory (bounded).

    ``path`` is relative to the workspace root (``""`` lists the root). Returns
    ``{"path", "items": [{name, size, is_dir}], "truncated"}`` or ``{"error"}``.
    """
    resolved = _resolve_in_workspace(path or ".")
    if isinstance(resolved, dict):
        return resolved
    session_name, abs_path = resolved

    result = call_executor_file_op(
        "list", {"session_name": session_name, "path": abs_path}
    )
    if "error" in result:
        return {"error": result["error"]}

    items = result.get("items") or []
    cap = settings.WORKSPACE_LIST_MAX_ITEMS
    truncated = len(items) > cap
    trimmed = [
        {"name": it.get("name"), "size": it.get("size"), "is_dir": it.get("is_dir")}
        for it in items[:cap]
    ]
    return {"path": abs_path, "items": trimmed, "truncated": truncated}


def search_workspace_files(directory: str, regex_pattern: str) -> dict[str, Any]:
    """Search filenames under a workspace directory by regex (bounded).

    ``directory`` is relative to the workspace root. Returns
    ``{"directory", "matches": [{name, path}], "truncated"}`` or ``{"error"}``.
    """
    resolved = _resolve_in_workspace(directory or ".")
    if isinstance(resolved, dict):
        return resolved
    session_name, abs_dir = resolved

    if not (regex_pattern or "").strip():
        return {"error": "regex_pattern is required."}

    result = call_executor_file_op(
        "search",
        {
            "session_name": session_name,
            "directory": abs_dir,
            "regex_pattern": regex_pattern,
        },
    )
    # /files/search returns a list (or a list with a single {"error": ...}).
    if isinstance(result, dict) and "error" in result:
        return {"error": result["error"]}
    matches = result if isinstance(result, list) else []
    if matches and isinstance(matches[0], dict) and "error" in matches[0]:
        return {"error": matches[0]["error"]}

    cap = settings.WORKSPACE_LIST_MAX_ITEMS
    truncated = len(matches) > cap
    trimmed = [{"name": m.get("name"), "path": m.get("path")} for m in matches[:cap]]
    return {"directory": abs_dir, "matches": trimmed, "truncated": truncated}
