"""Shared write-agent file-system tools for allowed-path agents."""

import os
from typing import Any

import tiktoken

from src.config.settings import settings
from src.logging import get_logger
from src.tools.authz import require_access
from src.tools.file_system_common import (
    create_directory as shared_create_directory,
)
from src.tools.file_system_common import (
    delete_file as shared_delete_file,
)
from src.tools.file_system_common import (
    directory_tree as shared_directory_tree,
)
from src.tools.file_system_common import (
    edit_file as shared_edit_file,
)
from src.tools.file_system_common import (
    file_not_found_message as shared_file_not_found_message,
)
from src.tools.file_system_common import (
    file_size as shared_file_size,
)
from src.tools.file_system_common import (
    get_file_info as shared_get_file_info,
)
from src.tools.file_system_common import (
    is_git_directory as shared_is_git_directory,
)
from src.tools.file_system_common import (
    is_path_within_allowed_dirs,
    is_sensitive_path,
)
from src.tools.file_system_common import (
    list_directory_with_sizes as shared_list_directory_with_sizes,
)
from src.tools.file_system_common import (
    move_file as shared_move_file,
)
from src.tools.file_system_common import (
    read_file_content as shared_read_file_content,
)
from src.tools.file_system_common import (
    read_media_file as shared_read_media_file,
)
from src.tools.file_system_common import (
    search_files as shared_search_files,
)
from src.tools.file_system_common import (
    write_file as shared_write_file,
)
from src.utils.file_system import beautify_if_json

logger = get_logger(__name__)

MAX_TOKEN_LENGTH = settings.MAX_TOKEN_LENGTH
MAX_LINES_LIMIT = settings.MAX_LINES_LIMIT


def _is_path_allowed(path: str) -> bool:
    """Check if the path is within the allowed directories."""
    if is_sensitive_path(path):
        logger.error(
            "Access denied: credential and env files (e.g. .env, .pem, SSH keys) "
            f"cannot be read or written via file tools at '{path}'. "
            "Playwright env files under a clone are provisioned by clone_repository."
        )
        return False

    if is_path_within_allowed_dirs(
        path,
        list(settings.allowed_paths_list),
        allow_system_temp=True,
    ):
        return True

    logger.error(
        f"Access denied: Attempted to access '{path}' outside of allowed directories. "
        f"Allowed: {', '.join(settings.allowed_paths_list)}. "
        "Use an absolute path under the session workspace or clone "
        "(e.g. /workspace/exec/<session>/…/home-app/specs/plan.md) — "
        "relative paths like specs/plan.md are rejected."
    )
    return False


def _is_git_directory(path: str) -> bool:
    """Check if the path is within a .git directory."""
    return shared_is_git_directory(path, logger)


def _read_file_content(
    file_path: str,
    start_index: int,
    has_max_lines: bool,
    max_lines: int,
    enc: Any,  # noqa: ANN401
) -> tuple[list[str], int, int, int, bool, bool]:
    """Read and process lines from a file."""
    return shared_read_file_content(
        file_path,
        start_index,
        has_max_lines,
        max_lines,
        enc,
        max_token_length=MAX_TOKEN_LENGTH,
        logger=logger,
    )


def read_text_file(file_path: str, start_line: int, max_lines: int) -> dict[str, Any]:
    """Read a text file with token-aware truncation and optional line range."""
    if max_lines is not None and max_lines > MAX_LINES_LIMIT:
        logger.warning(
            "max_lines_value_exceeds_maximum_allowed_value_of_setting_to",
            max_lines=max_lines,
            max_lines_limit=MAX_LINES_LIMIT,
            max_lines_limit_2=MAX_LINES_LIMIT,
        )
        max_lines = MAX_LINES_LIMIT

    if not _is_path_allowed(file_path):
        return {
            "path": file_path,
            "name": os.path.basename(file_path),
            "content": "",
            "token_count": 0,  # nosec B105: token count
            "size": 0,
            "total_lines": 0,
            "read_start_line": start_line,
            "lines_read": 0,
            "is_truncated": False,
            "error": "Access denied: File is outside the allowed directory.",
        }

    if _is_git_directory(file_path):
        return {
            "path": file_path,
            "name": os.path.basename(file_path),
            "content": "",
            "token_count": 0,  # nosec B105: token count
            "size": 0,
            "total_lines": 0,
            "read_start_line": start_line,
            "lines_read": 0,
            "is_truncated": False,
            "error": "Access denied: Cannot read files in .git directory. Modifications to .git folders are blocked for security reasons.",
        }

    try:
        enc = tiktoken.get_encoding("cl100k_base")
    except Exception as exc:
        return {
            "path": file_path,
            "name": os.path.basename(file_path),
            "content": "",
            "token_count": 0,  # nosec B105: token count
            "size": 0,
            "total_lines": 0,
            "read_start_line": start_line,
            "lines_read": 0,
            "is_truncated": False,
            "error": f"Failed to initialize token encoder: {exc}",
        }

    try:
        start_line = max(1, start_line)
        start_index = start_line - 1
        has_max_lines = max_lines is not None and max_lines > 0

        (
            content_lines,
            total_lines,
            lines_read,
            token_count,
            hit_max_limit,
            hit_token_limit,
        ) = _read_file_content(
            file_path,
            start_index,
            has_max_lines,
            max_lines or 0,
            enc,
        )

        content = "".join(content_lines)
        if (
            start_index == 0
            and lines_read == total_lines
            and file_path.lower().endswith(".json")
        ):
            content = beautify_if_json(content)

        is_truncated = (
            start_index > 0
            or hit_max_limit
            or hit_token_limit
            or (start_index + lines_read < total_lines)
        )
        truncation_reason = None
        if hit_token_limit:
            truncation_reason = f"hit MAX_TOKEN_LENGTH: {MAX_TOKEN_LENGTH}"
        elif hit_max_limit:
            truncation_reason = f"hit max_lines: {max_lines}"

        return {
            "path": file_path,
            "name": os.path.basename(file_path),
            "content": content,
            "token_count": token_count,
            "size": shared_file_size(file_path),
            "total_lines": total_lines,
            "read_start_line": start_line,
            "lines_read": lines_read,
            "is_truncated": is_truncated,
            "truncation_reason": truncation_reason,
        }
    except FileNotFoundError:
        return {
            "path": file_path,
            "name": os.path.basename(file_path),
            "content": "",
            "token_count": 0,  # nosec B105: token count
            "size": 0,
            "total_lines": 0,
            "read_start_line": start_line,
            "lines_read": 0,
            "is_truncated": False,
            "error": shared_file_not_found_message(file_path),
        }
    except Exception as exc:
        return {
            "path": file_path,
            "name": os.path.basename(file_path),
            "content": "",
            "token_count": 0,  # nosec B105: token count
            "size": 0,
            "total_lines": 0,
            "read_start_line": start_line,
            "lines_read": 0,
            "is_truncated": False,
            "error": str(exc),
        }


def search_files(directory: str, regex_pattern: str) -> list[dict[str, str]]:
    """Search file names recursively within a directory using a regex pattern."""
    return shared_search_files(
        directory,
        regex_pattern,
        is_path_allowed=_is_path_allowed,
        logger=logger,
    )


def read_media_file(file_path: str) -> dict[str, Any]:
    """Read a binary media file and return its content as base64."""
    return shared_read_media_file(file_path, is_path_allowed=_is_path_allowed)


@require_access(level="write")
def write_file(file_path: str, content: str, encoding: str = "utf-8") -> dict[str, Any]:
    """Write text content to a file, creating parent directories as needed."""
    return shared_write_file(
        file_path,
        content,
        encoding=encoding,
        is_path_allowed=_is_path_allowed,
        is_git_directory=_is_git_directory,
        beautify_content=beautify_if_json,
    )


@require_access(level="write")
def edit_file(file_path: str, search_pattern: str, replace_with: str) -> dict[str, Any]:
    """Edit a file by replacing an exact string pattern."""
    return shared_edit_file(
        file_path,
        search_pattern,
        replace_with,
        is_path_allowed=_is_path_allowed,
        is_git_directory=_is_git_directory,
        beautify_content=beautify_if_json,
    )


def get_file_info(file_path: str) -> dict[str, Any]:
    """Return metadata about a file or directory without reading its contents."""
    return shared_get_file_info(file_path, is_path_allowed=_is_path_allowed)


@require_access(level="write")
def move_file(source_path: str, destination_path: str) -> dict[str, Any]:
    """Move or rename a file or directory."""
    return shared_move_file(
        source_path,
        destination_path,
        is_path_allowed=_is_path_allowed,
        is_git_directory=_is_git_directory,
    )


@require_access(level="write")
def delete_file(file_path: str) -> dict[str, Any]:
    """Delete a single file."""
    return shared_delete_file(
        file_path,
        is_path_allowed=_is_path_allowed,
        is_git_directory=_is_git_directory,
    )


@require_access(level="write")
def create_directory(directory_path: str) -> dict[str, Any]:
    """Create a directory, including all intermediate parent directories."""
    return shared_create_directory(
        directory_path,
        is_path_allowed=_is_path_allowed,
    )


def list_directory_with_sizes(directory_path: str) -> dict[str, Any]:
    """List the immediate contents of a directory with file sizes."""
    return shared_list_directory_with_sizes(
        directory_path,
        is_path_allowed=_is_path_allowed,
    )


def directory_tree(
    directory_path: str,
    max_depth: int | None = None,
    show_hidden: bool = False,
) -> dict[str, Any]:
    """Generate a visual directory tree using the system `tree` command."""
    return shared_directory_tree(
        directory_path,
        max_depth=max_depth,
        show_hidden=show_hidden,
        is_path_allowed=_is_path_allowed,
        logger=logger,
    )
