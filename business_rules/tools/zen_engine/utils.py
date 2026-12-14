"""Utility functions for the Zen Engine validator."""

import os
import re
from typing import Optional, TypedDict

from src.logging import get_logger


class IssueContext(TypedDict, total=False):
    """A dictionary for holding the context of a validation issue."""

    node_name: Optional[str]  # noqa: UP007
    field_name: Optional[str]  # noqa: UP007


logger = get_logger(__name__)


def add_issue(
    issues: list[dict],
    file_path: str,
    level: str,
    message: str,
    context: Optional[IssueContext] = None,  # noqa: UP007
) -> None:
    """Add a validation issue to the issues list.

    Constructs a structured issue dict and appends it to ``issues``.
    Also logs the issue at the appropriate level (error, warning, or info).

    Args:
        issues: Mutable list to append the new issue dict to.
        file_path: Path to the file the issue relates to.
        level: Severity level string — ``"error"``, ``"warning"``, or ``"info"``.
        message: Human-readable description of the issue.
        context: Optional extra context such as ``node_name`` or ``field_name``.

    Returns:
        None. The issue is appended to the ``issues`` list in place.

    """
    if context is None:
        context = {}

    issue = {
        "level": level,  # "error", "warning", "info"
        "file": file_path,
        "message": message,
    }
    node_name = context.get("node_name")
    field_name = context.get("field_name")

    if node_name:
        issue["node"] = node_name
    if field_name:
        issue["field"] = field_name

    issues.append(issue)

    log_message = f"BP-{level.upper()} [{file_path}]"
    if node_name:
        log_message += f" (Node: {node_name})"
    log_message += f": {message}"

    if level == "error":
        logger.error("zen_engine_error", message=log_message)
    elif level == "warning":
        logger.warning("zen_engine_warning", message=log_message)
    else:
        logger.info("zen_engine_info", message=log_message)


def find_files(
    base_dir: str,
    extensions: Optional[list[str]] = None,  # noqa: UP007
    exclude_dirs: Optional[list[str]] = None,  # noqa: UP007
    exclude_patterns: Optional[list[str]] = None,  # noqa: UP007
    relative_to: Optional[str] = None,  # noqa: UP007
) -> list[dict]:
    """Recursively find all files with given extensions, excluding specified directories.

    Args:
        base_dir: Root directory to start the search from.
        extensions: List of file extensions to include (e.g. ``[".json", ".yaml"]``).
            If ``None`` or empty, all non-excluded files are returned.
        exclude_dirs: Directory names to skip entirely during traversal.
            Defaults to ``["node_modules", ".git"]``.
        exclude_patterns: Regex patterns matched against file names to skip.
            Defaults to patterns for hidden files and temporary/backup files.
        relative_to: Base path used to compute relative paths in results.
            Defaults to ``base_dir`` when not provided.

    Returns:
        List of dicts, each with keys:
            name (str): File name without extension.
            path (str): Path relative to ``relative_to``.
            full_path (str): Absolute path to the file.

    """
    if exclude_dirs is None:
        exclude_dirs = ["node_modules", ".git"]
    if exclude_patterns is None:
        exclude_patterns = [
            r"^\.",
            r"\.zip$",
            r"\.tar$",
            r"\.gz$",
            r"~$",
            r"\.bak$",
            r"\.tmp$",
        ]

    logger.debug(
        f"Searching for files with extensions {extensions} in {base_dir}",
        exclude_dirs=exclude_dirs,
        exclude_patterns=exclude_patterns,
    )

    found_files = []
    relative_base = relative_to or base_dir

    def should_exclude(path: str, is_dir: bool) -> bool:
        """Check if a file or directory should be excluded.

        Args:
            path: Absolute or relative path of the entry to evaluate.
            is_dir: True when the entry is a directory, False for files.

        Returns:
            True if the entry matches an exclusion rule and should be skipped.

        """
        if is_dir:
            return os.path.basename(path) in exclude_dirs
        name = os.path.basename(path)
        return any(
            re.search(pattern, name, re.IGNORECASE) for pattern in exclude_patterns
        )

    for root, dirs, files in os.walk(base_dir, topdown=True):
        # Exclude directories by modifying dirs in-place
        dirs[:] = [d for d in dirs if not should_exclude(os.path.join(root, d), True)]

        for file in files:
            if should_exclude(file, False):
                logger.debug("excluding_file", file=file)
                continue

            # If extensions are specified, filter by them. Otherwise, include all non-excluded files.
            if not extensions or any(file.endswith(ext) for ext in extensions):
                full_path = os.path.join(root, file)
                relative_path = os.path.relpath(full_path, relative_base)
                logger.debug("found_file", relative_path=relative_path)
                found_files.append(
                    {
                        "name": os.path.splitext(file)[0],
                        "path": relative_path,
                        "full_path": full_path,
                    }
                )

    logger.info("found_files", len=len(found_files))
    return found_files


def find_rule_files(base_dir: str, rules_dir: str = "rules") -> list[dict]:
    """Recursively find all rule files in the specified directory.

    Args:
        base_dir: The project root directory.
        rules_dir: Sub-directory name (relative to ``base_dir``) containing
            the rule files. Defaults to ``"rules"``.

    Returns:
        List of dicts (same format as :func:`find_files`) for every rule file
        found under ``base_dir/rules_dir``. Returns an empty list if the
        rules directory does not exist.

    """
    rules_path = os.path.join(base_dir, rules_dir)
    logger.debug("searching_for_rule_files_in", rules_path=rules_path)
    if not os.path.exists(rules_path):
        logger.warning("rules_directory_not_found", rules_path=rules_path)
        return []

    return find_files(rules_path, relative_to=base_dir)
