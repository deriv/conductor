"""Shared file-system tools for `/tmp`-only agents."""

import json
import os
from typing import Any

import tiktoken

from src.config.settings import settings
from src.logging import get_logger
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
    """Check if the path is within the configured temp directory."""
    temp_dir = settings.TEMP_PATH
    if not is_path_within_allowed_dirs(
        path,
        [temp_dir],
        allow_system_temp=False,
    ):
        logger.error(
            "access_denied_attempted_to_access_outside_of_the_allowed_dir",
            path=path,
            temp_dir=temp_dir,
        )
        return False
    return True


def _is_git_directory(path: str) -> bool:
    """Check if the path is within a `.git` directory."""
    return shared_is_git_directory(path, logger)


def _safe_file_size(file_path: str) -> int:
    try:
        return shared_file_size(file_path)
    except OSError:
        return 0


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
            "error": "Access denied: File is outside the allowed directory.",
            "total_lines": 0,
            "lines_read": 0,
            "is_truncated": False,
        }

    logger.info(
        "attempting_to_read_file_start_line_max_lines",
        file_path=file_path,
        start_line=start_line,
        max_lines=max_lines,
    )

    try:
        enc = tiktoken.get_encoding("cl100k_base")
    except Exception as exc:
        logger.error(
            f"Could not get tiktoken encoder: {exc}. Cannot count tokens.",
            exc_info=True,
        )
        return {
            "path": file_path,
            "name": os.path.basename(file_path),
            "token_count": 0,  # nosec B105: token count
            "size": _safe_file_size(file_path),
            "error": f"Failed to initialize token encoder: {exc}",
            "total_lines": 0,
            "lines_read": 0,
            "is_truncated": False,
        }

    actual_start_line = start_line if start_line and start_line > 0 else 1
    start_index = actual_start_line - 1
    has_max_lines = max_lines is not None and max_lines > 0

    try:
        (
            content_lines,
            total_lines,
            lines_read,
            current_token_count,
            hit_max_limit,
            hit_token_limit,
        ) = _read_file_content(file_path, start_index, has_max_lines, max_lines, enc)

        size = shared_file_size(file_path)
        content = "".join(content_lines)

        if not hit_token_limit and not hit_max_limit:
            try:
                data = json.loads(content)
                minified_content = json.dumps(data, separators=(",", ":"))
                minified_tokens = len(enc.encode(minified_content))
                logger.info(
                    "minified_json_reduced_tokens_from_to",
                    file_path=file_path,
                    current_token_count=current_token_count,
                    minified_tokens=minified_tokens,
                )
                content = minified_content
                current_token_count = minified_tokens
            except Exception as exc:
                logger.debug(
                    "could_not_minify_json_keeping_original",
                    file_path=file_path,
                    error=exc,
                )

        logger.info(
            "successfully_processed_total_tokens_read_total_lines",
            file_path=file_path,
            current_token_count=current_token_count,
            total_lines=total_lines,
        )

        result: dict[str, Any] = {
            "path": file_path,
            "name": os.path.basename(file_path),
            "content": content,
            "token_count": current_token_count,
            "size": size,
            "total_lines": total_lines,
            "read_start_line": actual_start_line,
            "lines_read": lines_read,
            "is_truncated": (actual_start_line > 1)
            or (lines_read < (total_lines - start_index)),
        }

        if hit_token_limit:
            result["truncation_reason"] = (
                f"Content truncated (hit MAX_TOKEN_LENGTH: {MAX_TOKEN_LENGTH} tokens)."
            )
        elif hit_max_limit:
            result["truncation_reason"] = (
                f"Content truncated (hit max_lines: {max_lines})."
            )

        return result
    except FileNotFoundError:
        logger.warning("file_not_found_on_read", file_path=file_path)
        return {
            "path": file_path,
            "name": os.path.basename(file_path),
            "content": "",
            "token_count": 0,  # nosec B105: token count
            "size": 0,
            "error": shared_file_not_found_message(file_path),
            "total_lines": 0,
            "lines_read": 0,
            "is_truncated": False,
        }
    except Exception as exc:
        logger.error(
            "failed_to_read_file", file_path=file_path, error=exc, exc_info=True
        )
        return {
            "path": file_path,
            "name": os.path.basename(file_path),
            "content": "",
            "token_count": 0,  # nosec B105: token count
            "size": 0,
            "error": str(exc),
            "total_lines": 0,
            "lines_read": 0,
            "is_truncated": False,
        }


def search_files(directory: str, regex_pattern: str) -> list[dict[str, Any]]:
    """Recursively search for files whose names match a regex pattern."""
    return shared_search_files(
        directory,
        regex_pattern,
        is_path_allowed=_is_path_allowed,
        logger=logger,
    )


def read_media_file(file_path: str) -> dict[str, Any]:
    """Read a binary media file and return its content as a base64-encoded string."""
    return shared_read_media_file(file_path, is_path_allowed=_is_path_allowed)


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


def move_file(source_path: str, destination_path: str) -> dict[str, Any]:
    """Move or rename a file or directory."""
    return shared_move_file(
        source_path,
        destination_path,
        is_path_allowed=_is_path_allowed,
        is_git_directory=_is_git_directory,
    )


def delete_file(file_path: str) -> dict[str, Any]:
    """Delete a single file."""
    return shared_delete_file(
        file_path,
        is_path_allowed=_is_path_allowed,
        is_git_directory=_is_git_directory,
    )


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
