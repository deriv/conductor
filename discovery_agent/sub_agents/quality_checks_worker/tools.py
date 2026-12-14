"""Measurement-only tools for the quality-checks worker. No GitHub / Slack / clone."""

import os

from src.browser.browser_tool import create_browser_tool
from src.tools.async_offload import offload_sync_tool
from src.tools.current_date import get_current_date
from src.tools.file_system_allowed_paths import (
    create_directory as _create_directory,
)
from src.tools.file_system_allowed_paths import (
    read_text_file,
    search_files,
)
from src.tools.file_system_allowed_paths import (
    write_file as _write_file,
)
from src.utils.session_workspace import current_session_workspace

from ...tools.performance import create_performance_tool
from ...tools.playwright import run_playwright_script

_DENIED = frozenset(
    {
        "create_github_issue",
        "clone_repository",
        "create_pull_request",
        "push_files",
        "slack_send_message",
        "post_file_to_slack",
    }
)


def _under_qvalidator(path: str) -> bool:
    # ponytail: string prefix — clone/obs dirs live on the executor volume and
    # may not exist on the ADK host (Path.resolve / is_dir would lie).
    normalized = os.path.normpath(os.path.expanduser((path or "").strip()))
    parts = normalized.replace("\\", "/").split("/")
    if "qvalidator" not in parts:
        return False
    workspace = current_session_workspace()
    if not workspace:
        return True
    root = os.path.normpath(os.path.join(workspace, "qvalidator"))
    return normalized == root or normalized.startswith(root + os.sep)


# Both wrappers must stay async: _write_file / _create_directory are async, and
# offload_sync_tool passes already-async callables through unchanged. A sync def
# returning the bare coroutine would surface as the ADK tool result itself,
# crashing request tracing with
# "PydanticSerializationError: Unable to serialize unknown type: <class 'coroutine'>".
async def write_file(file_path: str, content: str, encoding: str = "utf-8") -> dict:
    """Write observation artefacts under qvalidator/<run_id>/<group>/ only."""
    if not _under_qvalidator(file_path):
        return {
            "success": False,
            "error": "worker writes only under qvalidator/<run_id>/<isolation_group>/",
        }
    return await _write_file(file_path, content, encoding=encoding)


async def create_directory(directory_path: str) -> dict:
    """Create directories under the spawn observation tree only."""
    if not _under_qvalidator(directory_path):
        return {
            "success": False,
            "error": "worker writes only under qvalidator/<run_id>/<isolation_group>/",
        }
    return await _create_directory(directory_path)


def get_quality_checks_worker_tools() -> list:
    """Browser, performance, and file tools scoped by instruction to the spawn dir."""
    tools = [
        create_browser_tool(),
        create_performance_tool(),
        offload_sync_tool(read_text_file),
        offload_sync_tool(search_files),
        offload_sync_tool(write_file),
        offload_sync_tool(create_directory),
        offload_sync_tool(get_current_date),
        offload_sync_tool(run_playwright_script),
    ]
    names = {
        getattr(tool, "name", None) or getattr(tool, "__name__", "") for tool in tools
    }
    leaked = names & _DENIED
    if leaked:
        raise RuntimeError(f"quality-checks worker must not expose {sorted(leaked)}")
    return tools
