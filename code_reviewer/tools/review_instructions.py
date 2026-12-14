"""Tools for loading optional repository review instructions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.config.settings import settings
from src.logging import get_logger
from src.tools.file_system_common import is_path_within_allowed_dirs

logger = get_logger(__name__)

_MAX_CLAUDE_MD_BYTES = 64 * 1024


def _is_repo_path_allowed(repo_path: str) -> bool:
    """Return True when *repo_path* resolves inside the configured allowed paths."""
    allowed = list(settings.allowed_paths_list)
    return is_path_within_allowed_dirs(repo_path, allowed, allow_system_temp=True)


def _result(
    repo_path: str,
    *,
    found: bool,
    path: str | None = None,
    instructions: str = "",
    truncated: bool = False,
    error: str | None = None,
) -> dict[str, Any]:
    """Return the standard result shape for review-instruction discovery."""
    return {
        "repo_path": repo_path,
        "found": found,
        "path": path,
        "instructions": instructions,
        "truncated": truncated,
        "error": error,
    }


def _read_limited(file_path: Path) -> tuple[str, bool]:
    """Read ``file_path`` as UTF-8 text while enforcing a context-size cap."""
    with open(file_path, "rb") as fh:
        raw = fh.read(_MAX_CLAUDE_MD_BYTES)

    truncated = file_path.stat().st_size > len(raw)
    text = raw.decode("utf-8", errors="replace")
    if truncated:
        text += (
            "\n\n"
            f"[... content truncated: CLAUDE.md exceeds {_MAX_CLAUDE_MD_BYTES} bytes ...]"
        )
    return text, truncated


def read_claude_review_instructions(repo_path: str) -> dict[str, Any]:
    """Read optional repository-root ``CLAUDE.md`` instructions for PR review.

    Args:
        repo_path: Local repository clone path after checkout.

    Returns:
        A dictionary containing ``found: true`` with the file content when a
        root-level ``CLAUDE.md`` exists, or ``found: false`` when absent.

    """
    if not repo_path or not repo_path.strip():
        return _result(repo_path, found=False, error="repo_path must not be empty.")

    repo_path = repo_path.strip()
    if not _is_repo_path_allowed(repo_path):
        logger.error(
            "claude_review_instructions_access_denied",
            repo_path=repo_path,
            allowed=settings.allowed_paths_list,
        )
        return _result(
            repo_path,
            found=False,
            error=(
                f"Access denied: '{repo_path}' is outside the configured allowed "
                "directories. Ensure the repository was cloned to an allowed path."
            ),
        )

    repo_root = Path(repo_path)
    if not repo_root.is_dir():
        return _result(
            repo_path,
            found=False,
            error=f"Path does not exist or is not a directory: {repo_path}",
        )

    claude_md = repo_root / "CLAUDE.md"
    if not claude_md.is_file():
        return _result(repo_path, found=False, path=str(claude_md))

    if not is_path_within_allowed_dirs(
        str(claude_md),
        [str(repo_root)],
        allow_system_temp=False,
    ):
        logger.error(
            "claude_review_instructions_symlink_denied",
            repo_path=repo_path,
            path=str(claude_md),
        )
        return _result(
            repo_path,
            found=False,
            path=str(claude_md),
            error="Access denied: CLAUDE.md must resolve inside the repository root.",
        )

    try:
        instructions, truncated = _read_limited(claude_md)
    except OSError as exc:
        logger.warning(
            "claude_review_instructions_read_failed",
            repo_path=repo_path,
            path=str(claude_md),
            error=exc,
        )
        return _result(
            repo_path,
            found=False,
            path=str(claude_md),
            error=f"Unable to read CLAUDE.md: {exc}",
        )

    return _result(
        repo_path,
        found=True,
        path=str(claude_md),
        instructions=instructions,
        truncated=truncated,
    )
