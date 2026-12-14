"""Progressive-disclosure tools for repository-defined Agent Skills.

Agent Skills are intentionally loaded in stages:
- discovery: only frontmatter metadata for every available skill
- activation: full ``SKILL.md`` for one relevant skill
- resource loading: one referenced file at a time

This keeps broad repository inspection cheap while still letting the
issue-to-PR agent follow project-specific instructions when they are relevant.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from src.config.settings import settings
from src.logging import get_logger
from src.tools.executor_client import call_executor_file_op, run_sync
from src.tools.file_system_common import (
    executor_path_info,
    executor_session_for_path,
    is_path_within_allowed_dirs,
)

logger = get_logger(__name__)

# Ordered list of directory names (relative to the repo root) that may contain
# skill sub-directories.  Each sub-directory must hold a ``SKILL.md`` file to
# be considered a skill.
_SKILL_SEARCH_ROOTS: tuple[str, ...] = (
    ".agents/skills",
    "skills",
    ".cursor/skills",
    ".claude/skills",
    ".github/skills",
)

# Maximum number of bytes to read when extracting frontmatter.
_MAX_FRONTMATTER_BYTES = 8 * 1024  # 8 KiB

# Maximum number of bytes read from a single skill/resource file to guard
# against accidentally huge files consuming the entire context window.
_MAX_SKILL_FILE_BYTES = 64 * 1024  # 64 KiB

_SKILL_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_OPTIONAL_FRONTMATTER_FIELDS = (
    "license",
    "compatibility",
    "metadata",
    "allowed-tools",
)
# ``resources`` is used by quality-automation skill packs (e.g. playwright-skills).
_RESOURCE_ROOTS = ("references", "resources", "assets", "scripts")

# Cap how deep we walk under a search root looking for nested skill packs
# (e.g. skills/playwright-skills/playwright/SKILL.md). Skills do not nest
# inside other skills — once SKILL.md is found, that directory is a leaf.
_MAX_SKILL_NESTING_DEPTH = 5


def _is_repo_path_allowed(repo_path: str) -> bool:
    """Return True when *repo_path* resolves inside the configured allowed paths."""
    allowed = list(settings.allowed_paths_list)
    return is_path_within_allowed_dirs(repo_path, allowed, allow_system_temp=True)


def _error_result(repo_path: str, error: str) -> dict[str, Any]:
    """Return the standard top-level error shape for list/load tools."""
    return {
        "repo_path": repo_path,
        "skills": [],
        "skills_found": 0,
        "searched_locations": [],
        "error": error,
    }


def _validate_repo_root(repo_path: str) -> tuple[Path | None, dict[str, Any] | None]:
    """Validate and normalize a repository path."""
    if not repo_path or not repo_path.strip():
        return None, _error_result(repo_path, "repo_path must not be empty.")

    repo_path = repo_path.strip()

    if not _is_repo_path_allowed(repo_path):
        logger.error(
            "repository_skills_access_denied",
            repo_path=repo_path,
            allowed=settings.allowed_paths_list,
        )
        return None, _error_result(
            repo_path,
            (
                f"Access denied: '{repo_path}' is outside the configured allowed "
                "directories. Ensure the repository was cloned to an allowed path."
            ),
        )

    session_name = executor_session_for_path(repo_path)
    if session_name is not None:
        result = call_executor_file_op(
            "list", {"session_name": session_name, "path": repo_path}
        )
        if "error" in result:
            return None, _error_result(
                repo_path,
                f"Path does not exist or is not a directory: {repo_path}",
            )
        return Path(repo_path), None

    repo_root = Path(repo_path)
    if not repo_root.is_dir():
        return None, _error_result(
            repo_path,
            f"Path does not exist or is not a directory: {repo_path}",
        )

    return repo_root, None


def _read_executor_limited(
    file_path: str,
    max_bytes: int = _MAX_SKILL_FILE_BYTES,
) -> str:
    """Read up to *max_bytes* from an executor-hosted text file."""
    session_name = executor_session_for_path(file_path)
    if session_name is None:
        return "[error reading file: path is not in the executor workspace]"

    result = call_executor_file_op(
        "read", {"session_name": session_name, "path": file_path}
    )
    if "error" in result:
        return f"[error reading file: {result['error']}]"

    raw = str(result.get("content", "")).encode("utf-8")[:max_bytes]
    text = raw.decode("utf-8", errors="replace")
    item = run_sync(executor_path_info(file_path))
    if item is not None and int(item.get("size") or 0) > max_bytes:
        text += f"\n\n[... content truncated: file exceeds {max_bytes} bytes ...]"
    return text


def _read_limited(file_path: Path, max_bytes: int = _MAX_SKILL_FILE_BYTES) -> str:
    """Read up to *max_bytes* from *file_path* as UTF-8 text."""
    try:
        with open(file_path, "rb") as fh:
            raw = fh.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        if len(raw) == max_bytes and file_path.stat().st_size > max_bytes:
            text += f"\n\n[... content truncated: file exceeds {max_bytes} bytes ...]"
        return text
    except OSError as exc:
        return f"[error reading file: {exc}]"


def _frontmatter_block_from_text(text: str) -> str | None:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None

    for idx, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return "\n".join(lines[1:idx])

    return None


def _read_frontmatter_block(skill_md: Path) -> str | None:
    """Return the YAML frontmatter block from ``SKILL.md`` without body content."""
    try:
        with open(skill_md, "rb") as fh:
            raw = fh.read(_MAX_FRONTMATTER_BYTES)
    except OSError as exc:
        logger.warning(
            "repository_skill_frontmatter_read_failed",
            skill_md=str(skill_md),
            error=exc,
        )
        return None

    text = raw.decode("utf-8", errors="replace")
    return _frontmatter_block_from_text(text)


def _validate_frontmatter(skill_dir: Path, frontmatter: Any) -> dict[str, Any] | None:
    """Validate and normalize Agent Skills frontmatter."""
    if not isinstance(frontmatter, dict):
        return None

    name = frontmatter.get("name")
    description = frontmatter.get("description")

    if not isinstance(name, str) or not (1 <= len(name) <= 64):
        return None
    if not _SKILL_NAME_RE.fullmatch(name):
        return None
    if name != skill_dir.name:
        logger.warning(
            "repository_skill_name_mismatch",
            skill_dir=str(skill_dir),
            frontmatter_name=name,
            directory_name=skill_dir.name,
        )
        return None

    if not isinstance(description, str) or not (1 <= len(description) <= 1024):
        return None

    validated: dict[str, Any] = {
        "name": name,
        "description": description,
        "path": str(skill_dir),
    }
    for field in _OPTIONAL_FRONTMATTER_FIELDS:
        if field in frontmatter:
            validated[field] = frontmatter[field]

    return validated


def _read_skill_frontmatter(skill_dir: Path) -> dict[str, Any] | None:
    """Read and validate frontmatter for one skill directory."""
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None

    block = _read_frontmatter_block(skill_md)
    if block is None:
        logger.warning(
            "repository_skill_frontmatter_missing_or_too_large",
            skill_dir=str(skill_dir),
        )
        return None

    try:
        parsed = yaml.safe_load(block)
    except yaml.YAMLError as exc:
        logger.warning(
            "repository_skill_frontmatter_invalid_yaml",
            skill_dir=str(skill_dir),
            error=exc,
        )
        return None

    validated = _validate_frontmatter(skill_dir, parsed)
    if validated is None:
        logger.warning(
            "repository_skill_frontmatter_invalid",
            skill_dir=str(skill_dir),
        )
    return validated


def _read_executor_skill_frontmatter(skill_dir: Path) -> dict[str, Any] | None:
    """Read and validate frontmatter for one executor-hosted skill directory."""
    skill_md = str(skill_dir / "SKILL.md")
    text = _read_executor_limited(skill_md, _MAX_FRONTMATTER_BYTES)
    if text.startswith("[error reading file:"):
        return None

    block = _frontmatter_block_from_text(text)
    if block is None:
        logger.warning(
            "repository_skill_frontmatter_missing_or_too_large",
            skill_dir=str(skill_dir),
        )
        return None

    try:
        parsed = yaml.safe_load(block)
    except yaml.YAMLError as exc:
        logger.warning(
            "repository_skill_frontmatter_invalid_yaml",
            skill_dir=str(skill_dir),
            error=exc,
        )
        return None

    validated = _validate_frontmatter(skill_dir, parsed)
    if validated is None:
        logger.warning(
            "repository_skill_frontmatter_invalid",
            skill_dir=str(skill_dir),
        )
    return validated


def _append_unique_skill(
    skills: list[dict[str, Any]],
    seen_names: set[str],
    skill: dict[str, Any],
) -> None:
    """Append *skill* when its name has not been seen yet."""
    name = skill["name"]
    if name in seen_names:
        logger.warning(
            "repository_skill_duplicate_name",
            skill_name=name,
            skill_path=skill["path"],
        )
        return
    seen_names.add(name)
    skills.append(skill)


def _discover_executor_skills_under(
    directory: Path,
    session_name: str,
    skills: list[dict[str, Any]],
    seen_names: set[str],
    depth: int,
) -> None:
    """Recursively discover skills under an executor-hosted directory."""
    if depth > _MAX_SKILL_NESTING_DEPTH:
        return

    result = call_executor_file_op(
        "list", {"session_name": session_name, "path": str(directory)}
    )
    if "error" in result:
        return

    # A directory with SKILL.md is a skill leaf — do not recurse into it.
    skill = _read_executor_skill_frontmatter(directory)
    if skill is not None:
        _append_unique_skill(skills, seen_names, skill)
        return

    for item in sorted(
        result.get("items", []), key=lambda entry: entry.get("name", "")
    ):
        if not item.get("is_dir"):
            continue
        child = directory / str(item.get("name", ""))
        _discover_executor_skills_under(
            child, session_name, skills, seen_names, depth + 1
        )


def _discover_executor_skills(
    repo_root: Path,
    session_name: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return valid skill frontmatter entries from an executor-hosted repo."""
    skills: list[dict[str, Any]] = []
    searched_locations: list[str] = []
    seen_names: set[str] = set()

    for search_root_name in _SKILL_SEARCH_ROOTS:
        search_root = repo_root / search_root_name
        searched_locations.append(str(search_root))
        result = call_executor_file_op(
            "list", {"session_name": session_name, "path": str(search_root)}
        )
        if "error" in result:
            continue

        for item in sorted(
            result.get("items", []), key=lambda entry: entry.get("name", "")
        ):
            if not item.get("is_dir"):
                continue
            candidate = search_root / str(item.get("name", ""))
            _discover_executor_skills_under(
                candidate, session_name, skills, seen_names, depth=1
            )

    return skills, searched_locations


def _discover_local_skills_under(
    directory: Path,
    skills: list[dict[str, Any]],
    seen_names: set[str],
    depth: int,
) -> None:
    """Recursively discover skills under a local directory."""
    if depth > _MAX_SKILL_NESTING_DEPTH or not directory.is_dir():
        return

    # A directory with SKILL.md is a skill leaf — do not recurse into it.
    skill = _read_skill_frontmatter(directory)
    if skill is not None:
        _append_unique_skill(skills, seen_names, skill)
        return

    try:
        children = sorted(directory.iterdir())
    except OSError as exc:
        logger.warning(
            "repository_skill_dir_list_failed",
            directory=str(directory),
            error=exc,
        )
        return

    for candidate in children:
        if candidate.is_dir():
            _discover_local_skills_under(candidate, skills, seen_names, depth + 1)


def _discover_skills(repo_root: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Return valid skill frontmatter entries and searched locations.

    Searches each configured root and walks nested pack folders (for example
    ``skills/playwright-skills/playwright/``) so quality-automation skill packs
    are discoverable without flattening the tree.
    """
    session_name = executor_session_for_path(str(repo_root))
    if session_name is not None:
        return _discover_executor_skills(repo_root, session_name)

    skills: list[dict[str, Any]] = []
    searched_locations: list[str] = []
    seen_names: set[str] = set()

    for search_root_name in _SKILL_SEARCH_ROOTS:
        search_root = repo_root / search_root_name
        searched_locations.append(str(search_root))

        if not search_root.is_dir():
            continue

        for candidate in sorted(search_root.iterdir()):
            if not candidate.is_dir():
                continue
            _discover_local_skills_under(candidate, skills, seen_names, depth=1)

    return skills, searched_locations


def _find_skill(repo_root: Path, skill_name: str) -> dict[str, Any] | None:
    """Find a skill by frontmatter name."""
    skills, _ = _discover_skills(repo_root)
    for skill in skills:
        if skill["name"] == skill_name:
            return skill
    return None


def _list_available_resources(skill_dir: Path) -> list[str]:
    """List resource files under spec-defined resource directories without content."""
    session_name = executor_session_for_path(str(skill_dir))
    if session_name is not None:
        resources: list[str] = []

        def _walk(root: str) -> None:
            result = call_executor_file_op(
                "list", {"session_name": session_name, "path": root}
            )
            if "error" in result:
                return
            for item in result.get("items", []):
                item_path = str(
                    item.get("path") or os.path.join(root, item.get("name", ""))
                )
                if item.get("is_dir"):
                    _walk(item_path)
                else:
                    resources.append(
                        os.path.relpath(item_path, str(skill_dir)).replace(os.sep, "/")
                    )

        for root_name in _RESOURCE_ROOTS:
            _walk(str(skill_dir / root_name))
        return sorted(resources)

    resources: list[str] = []
    for root_name in _RESOURCE_ROOTS:
        root = skill_dir / root_name
        if not root.is_dir():
            continue
        for file_path in sorted(root.rglob("*")):
            if file_path.is_file():
                resources.append(file_path.relative_to(skill_dir).as_posix())
    return resources


def _is_path_within_directory(path: Path, directory: Path) -> bool:
    """Return True when *path* resolves inside *directory*."""
    try:
        path_real = os.path.realpath(path)
        directory_real = os.path.realpath(directory)
        return os.path.commonpath([path_real, directory_real]) == directory_real
    except ValueError:
        return False


def list_repository_skills(repo_path: str) -> dict[str, Any]:
    """Discover repository Agent Skills by reading only SKILL.md frontmatter.

    Call this immediately after cloning a repository. This is the discovery
    stage of the Agent Skills progressive-disclosure model: it returns names,
    descriptions, and optional frontmatter fields only. It does not return the
    SKILL.md body or any referenced files.

    Args:
        repo_path: Absolute path to the root of the locally cloned repository.

    Returns:
        A dict with:
        - ``skills``: list of discovered skills with valid frontmatter
        - ``skills_found``: total number of skills discovered
        - ``searched_locations``: list of directories that were scanned
        - ``error``: present only when a top-level error prevented the scan

    """
    repo_root, error = _validate_repo_root(repo_path)
    if error is not None:
        return error

    assert repo_root is not None  # nosec B101
    skills, searched_locations = _discover_skills(repo_root)

    logger.info(
        "list_repository_skills_complete",
        repo_path=str(repo_root),
        skills_found=len(skills),
    )

    return {
        "skills": skills,
        "skills_found": len(skills),
        "searched_locations": searched_locations,
    }


def load_repository_skill(repo_path: str, skill_name: str) -> dict[str, Any]:
    """Load one repository skill's full SKILL.md content.

    Call this only after ``list_repository_skills`` shows that a skill is
    relevant to the current task. This returns the full SKILL.md text for one
    skill plus the list of available resource files, but does not load any
    resource file content.
    """
    repo_root, error = _validate_repo_root(repo_path)
    if error is not None:
        return error

    if not skill_name or not skill_name.strip():
        return {
            "repo_path": repo_path,
            "skill_name": skill_name,
            "error": "skill_name must not be empty.",
        }

    assert repo_root is not None  # nosec B101
    skill = _find_skill(repo_root, skill_name.strip())
    if skill is None:
        return {
            "repo_path": str(repo_root),
            "skill_name": skill_name,
            "error": f"Skill not found: {skill_name}",
        }

    skill_dir = Path(skill["path"])
    skill_md = skill_dir / "SKILL.md"
    session_name = executor_session_for_path(str(skill_dir))
    return {
        "name": skill["name"],
        "description": skill["description"],
        "path": str(skill_dir),
        "instructions": _read_executor_limited(str(skill_md))
        if session_name is not None
        else _read_limited(skill_md),
        "available_resources": _list_available_resources(skill_dir),
    }


def load_repository_skill_resource(
    repo_path: str,
    skill_name: str,
    resource_path: str,
) -> dict[str, Any]:
    """Load one file from a repository skill directory.

    ``resource_path`` must be relative to the skill directory, such as
    ``references/REFERENCE.md``. Path traversal and symlink escapes are denied.
    """
    repo_root, error = _validate_repo_root(repo_path)
    if error is not None:
        return error

    if not skill_name or not skill_name.strip():
        return {
            "repo_path": repo_path,
            "skill_name": skill_name,
            "error": "skill_name must not be empty.",
        }
    if not resource_path or not resource_path.strip():
        return {
            "repo_path": repo_path,
            "skill_name": skill_name,
            "resource_path": resource_path,
            "error": "resource_path must not be empty.",
        }

    assert repo_root is not None  # nosec B101
    skill = _find_skill(repo_root, skill_name.strip())
    if skill is None:
        return {
            "repo_path": str(repo_root),
            "skill_name": skill_name,
            "error": f"Skill not found: {skill_name}",
        }

    skill_dir = Path(skill["path"])
    requested_path = skill_dir / resource_path.strip()

    if not _is_path_within_directory(requested_path, skill_dir):
        return {
            "repo_path": str(repo_root),
            "skill_name": skill["name"],
            "resource_path": resource_path,
            "error": "Access denied: resource_path must stay within the skill directory.",
        }

    if not _is_repo_path_allowed(str(requested_path)):
        return {
            "repo_path": str(repo_root),
            "skill_name": skill["name"],
            "resource_path": resource_path,
            "error": "Access denied: resource file is outside the configured allowed directories.",
        }

    session_name = executor_session_for_path(str(requested_path))
    if session_name is not None:
        item = run_sync(executor_path_info(str(requested_path)))
        if item is None or item.get("is_dir"):
            return {
                "repo_path": str(repo_root),
                "skill_name": skill["name"],
                "resource_path": resource_path,
                "error": f"Resource not found: {resource_path}",
            }
        return {
            "name": skill["name"],
            "path": str(requested_path),
            "resource_path": requested_path.relative_to(skill_dir).as_posix(),
            "content": _read_executor_limited(str(requested_path)),
            "size": item.get("size", 0),
        }

    if not requested_path.is_file():
        return {
            "repo_path": str(repo_root),
            "skill_name": skill["name"],
            "resource_path": resource_path,
            "error": f"Resource not found: {resource_path}",
        }

    return {
        "name": skill["name"],
        "path": str(requested_path),
        "resource_path": requested_path.relative_to(skill_dir).as_posix(),
        "content": _read_limited(requested_path),
        "size": requested_path.stat().st_size,
    }
