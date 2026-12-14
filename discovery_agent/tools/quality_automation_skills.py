"""Read-only helpers for the background-synced quality-automation skills mirror.

These wrap ``issue_to_pr_agent.tools.read_repo_skills`` against the local mirror
root. They never trigger a sync and never block waiting for one.
"""

from __future__ import annotations

from typing import Any

from issue_to_pr_agent.tools.read_repo_skills import (
    list_repository_skills,
    load_repository_skill,
    load_repository_skill_resource,
)
from src.tools.quality_automation_skills_sync import get_skills_mirror_root


def _mirror_unavailable_error(**extra: Any) -> dict[str, Any]:
    root = get_skills_mirror_root()
    skills_dir = root / "skills"
    return {
        "repo_path": str(root),
        "skills": [],
        "skills_found": 0,
        "searched_locations": [],
        "error": (
            f"Quality-automation skills mirror is not ready at '{skills_dir}'. "
            "Background sync may still be running — retry shortly, or clone "
            "the quality-automation repo and call list_repository_skills on the clone."
        ),
        **extra,
    }


def _mirror_ready() -> bool:
    return (get_skills_mirror_root() / "skills").is_dir()


def list_quality_automation_skills() -> dict[str, Any]:
    """List skills from the local quality-automation skills mirror (frontmatter only).

    Prefer this over cloning when you only need vendored ``skills/`` packs.
    Does not trigger or wait for background sync.
    """
    if not _mirror_ready():
        return _mirror_unavailable_error()
    return list_repository_skills(str(get_skills_mirror_root()))


def load_quality_automation_skill(skill_name: str) -> dict[str, Any]:
    """Load one skill's full SKILL.md from the local quality-automation mirror.

    Call after ``list_quality_automation_skills`` shows a relevant skill.
    Does not trigger or wait for background sync.
    """
    if not _mirror_ready():
        return _mirror_unavailable_error(skill_name=skill_name)
    return load_repository_skill(str(get_skills_mirror_root()), skill_name)


def load_quality_automation_skill_resource(
    skill_name: str,
    resource_path: str,
) -> dict[str, Any]:
    """Load one resource file from a quality-automation mirror skill.

    ``resource_path`` is relative to the skill directory (e.g.
    ``resources/02-page-object-model.md``). Does not trigger or wait for sync.
    """
    if not _mirror_ready():
        return _mirror_unavailable_error(
            skill_name=skill_name,
            resource_path=resource_path,
        )
    return load_repository_skill_resource(
        str(get_skills_mirror_root()),
        skill_name,
        resource_path,
    )
