"""Tests for progressive-disclosure repository skill tools."""

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from issue_to_pr_agent.tools.read_repo_skills import (  # noqa: E402
    list_repository_skills,
    load_repository_skill,
    load_repository_skill_resource,
)
from src.utils.session_workspace import (  # noqa: E402
    bind_session_workspace,
    current_session_workspace,
    release_session_workspace,
)


def _skill_md(name: str, description: str, body: str = "Follow these steps.") -> str:
    """Return a spec-valid SKILL.md body."""
    return f"""---
name: {name}
description: {description}
license: Apache-2.0
metadata:
  owner: platform
allowed-tools: Read
---

# {name}

{body}
"""


def _make_skill(
    repo_path: Path,
    skill_name: str,
    *,
    description: str = "Use when working on repository-specific conventions.",
    body: str = "Follow these repository conventions.",
    search_root: str = ".agents/skills",
    filename_content: str | None = None,
) -> Path:
    """Create a skill directory under a repository fixture."""
    skill_dir = repo_path / search_root / skill_name
    skill_dir.mkdir(parents=True)
    content = filename_content or _skill_md(skill_name, description, body)
    (skill_dir / "SKILL.md").write_text(content)
    return skill_dir


def _with_allowed_path(repo_path: Path):
    """Patch allowed-path checks for repository skill tools."""
    return patch(
        "issue_to_pr_agent.tools.read_repo_skills._is_repo_path_allowed",
        return_value=True,
    )


def test_list_repository_skills_rejects_empty_repo_path() -> None:
    result = list_repository_skills("")

    assert result["error"]  # nosec
    assert result["skills_found"] == 0  # nosec


def test_list_repository_skills_rejects_disallowed_path(tmp_path: Path) -> None:
    with patch(
        "issue_to_pr_agent.tools.read_repo_skills._is_repo_path_allowed",
        return_value=False,
    ):
        result = list_repository_skills(str(tmp_path))

    assert "Access denied" in result["error"]  # nosec
    assert result["skills_found"] == 0  # nosec


def test_list_repository_skills_returns_frontmatter_only(tmp_path: Path) -> None:
    _make_skill(
        tmp_path,
        "repo-style",
        description="Use when changing repository code style.",
        body="SECRET BODY THAT SHOULD NOT APPEAR IN DISCOVERY.",
    )

    with _with_allowed_path(tmp_path):
        result = list_repository_skills(str(tmp_path))

    assert result["skills_found"] == 1  # nosec
    skill = result["skills"][0]
    assert skill["name"] == "repo-style"  # nosec
    assert skill["description"] == "Use when changing repository code style."  # nosec
    assert skill["license"] == "Apache-2.0"  # nosec
    assert skill["metadata"] == {"owner": "platform"}  # nosec
    assert skill["allowed-tools"] == "Read"  # nosec
    assert "instructions" not in skill  # nosec
    assert "SECRET BODY" not in str(result)  # nosec


def test_list_repository_skills_reads_executor_workspace(monkeypatch) -> None:
    bind_session_workspace("issue-session")
    try:
        ws_root = current_session_workspace()
        repo_path = f"{ws_root}/github_tools_abcd/repo"
        skill_dir = f"{repo_path}/.agents/skills/repo-style"
        skill_md = f"{skill_dir}/SKILL.md"
        skill_body = _skill_md(
            "repo-style",
            "Use when changing repository code style.",
            "Executor-hosted instructions.",
        )

        def _fake_file_op(endpoint: str, payload: dict) -> dict:
            path = payload["path"]
            if endpoint == "read" and path == skill_md:
                return {"content": skill_body}
            if endpoint == "list" and path == repo_path:
                return {"items": []}
            if endpoint == "list" and path == f"{repo_path}/.agents/skills":
                return {
                    "items": [
                        {
                            "name": "repo-style",
                            "path": skill_dir,
                            "is_dir": True,
                            "size": 0,
                        }
                    ]
                }
            if endpoint == "list" and path == skill_dir:
                return {"items": [{"name": "SKILL.md", "path": skill_md, "size": 128}]}
            if endpoint == "list" and path == f"{skill_dir}/references":
                return {"error": "not found"}
            if endpoint == "list" and path == f"{skill_dir}/assets":
                return {"error": "not found"}
            if endpoint == "list" and path == f"{skill_dir}/scripts":
                return {"error": "not found"}
            return {"error": "not found"}

        monkeypatch.setattr(
            "issue_to_pr_agent.tools.read_repo_skills.call_executor_file_op",
            _fake_file_op,
        )
        monkeypatch.setattr(
            "issue_to_pr_agent.tools.read_repo_skills.executor_path_info",
            lambda path: {"size": len(skill_body)} if path == skill_md else None,
        )

        listed = list_repository_skills(repo_path)
        loaded = load_repository_skill(repo_path, "repo-style")

        assert listed["skills_found"] == 1  # nosec
        assert listed["skills"][0]["name"] == "repo-style"  # nosec
        assert "instructions" not in listed["skills"][0]  # nosec
        assert "Executor-hosted instructions." in loaded["instructions"]  # nosec
    finally:
        release_session_workspace()


def test_list_repository_skills_discovers_nested_skill_packs(tmp_path: Path) -> None:
    """quality-automation vendors packs like skills/playwright-skills/playwright/."""
    _make_skill(
        tmp_path,
        "playwright",
        description="Use when writing Playwright tests.",
        search_root="skills/playwright-skills",
    )
    _make_skill(
        tmp_path,
        "qa-mailisk-api",
        description="Use when retrieving email OTP via Mailisk.",
        search_root="skills/playwright-skills",
    )
    _make_skill(
        tmp_path,
        "bug-to-github-issue",
        description="Use when filing mobile QA findings as GitHub issues.",
        search_root="skills/qaclaw-mobile/mobile-qa-automation",
    )
    # Flat skill still works.
    _make_skill(tmp_path, "plain-skill", search_root="skills")

    with _with_allowed_path(tmp_path):
        result = list_repository_skills(str(tmp_path))

    names = {skill["name"] for skill in result["skills"]}
    assert names == {  # nosec
        "playwright",
        "qa-mailisk-api",
        "bug-to-github-issue",
        "plain-skill",
    }


def test_load_repository_skill_lists_resources_directory(tmp_path: Path) -> None:
    skill_dir = _make_skill(
        tmp_path,
        "playwright",
        search_root="skills/playwright-skills",
        body="See resources for details.",
    )
    (skill_dir / "resources").mkdir()
    (skill_dir / "resources" / "01-project-structure.md").write_text("Structure.")

    with _with_allowed_path(tmp_path):
        result = load_repository_skill(str(tmp_path), "playwright")

    assert result["name"] == "playwright"  # nosec
    assert result["available_resources"] == [  # nosec
        "resources/01-project-structure.md",
    ]


def test_list_repository_skills_discovers_multiple_search_roots(tmp_path: Path) -> None:
    _make_skill(tmp_path, "agent-skill", search_root=".agents/skills")
    _make_skill(tmp_path, "plain-skill", search_root="skills")
    _make_skill(tmp_path, "cursor-skill", search_root=".cursor/skills")
    _make_skill(tmp_path, "claude-skill", search_root=".claude/skills")
    _make_skill(tmp_path, "github-skill", search_root=".github/skills")

    with _with_allowed_path(tmp_path):
        result = list_repository_skills(str(tmp_path))

    names = {skill["name"] for skill in result["skills"]}
    assert names == {  # nosec
        "agent-skill",
        "plain-skill",
        "cursor-skill",
        "claude-skill",
        "github-skill",
    }


def test_list_repository_skills_skips_malformed_frontmatter(tmp_path: Path) -> None:
    _make_skill(
        tmp_path,
        "bad-skill",
        filename_content="---\nname: [not valid yaml\n---\nBody.",
    )

    with _with_allowed_path(tmp_path):
        result = list_repository_skills(str(tmp_path))

    assert result["skills_found"] == 0  # nosec


def test_list_repository_skills_skips_name_mismatch(tmp_path: Path) -> None:
    _make_skill(
        tmp_path,
        "directory-name",
        filename_content=_skill_md("frontmatter-name", "Use when testing mismatch."),
    )

    with _with_allowed_path(tmp_path):
        result = list_repository_skills(str(tmp_path))

    assert result["skills_found"] == 0  # nosec


def test_list_repository_skills_skips_invalid_name(tmp_path: Path) -> None:
    _make_skill(
        tmp_path,
        "invalid-name",
        filename_content="""---
name: Invalid-Name
description: Use when testing invalid names.
---

Body.
""",
    )

    with _with_allowed_path(tmp_path):
        result = list_repository_skills(str(tmp_path))

    assert result["skills_found"] == 0  # nosec


def test_list_repository_skills_skips_description_over_limit(tmp_path: Path) -> None:
    _make_skill(
        tmp_path,
        "long-description",
        filename_content=_skill_md("long-description", "x" * 1025),
    )

    with _with_allowed_path(tmp_path):
        result = list_repository_skills(str(tmp_path))

    assert result["skills_found"] == 0  # nosec


def test_list_repository_skills_skips_missing_frontmatter(tmp_path: Path) -> None:
    _make_skill(
        tmp_path,
        "missing-frontmatter",
        filename_content="# Not valid\nNo frontmatter here.",
    )

    with _with_allowed_path(tmp_path):
        result = list_repository_skills(str(tmp_path))

    assert result["skills_found"] == 0  # nosec


def test_load_repository_skill_returns_full_skill_and_resource_list(
    tmp_path: Path,
) -> None:
    skill_dir = _make_skill(
        tmp_path,
        "repo-style",
        body="Full instructions are loaded only during activation.",
    )
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "REFERENCE.md").write_text("Detailed reference.")
    (skill_dir / "assets").mkdir()
    (skill_dir / "assets" / "template.txt").write_text("Template.")
    (skill_dir / "scripts").mkdir()
    (skill_dir / "scripts" / "check.py").write_text("print('ok')")

    with _with_allowed_path(tmp_path):
        result = load_repository_skill(str(tmp_path), "repo-style")

    assert result["name"] == "repo-style"  # nosec
    assert "Full instructions" in result["instructions"]  # nosec
    assert result["available_resources"] == [  # nosec
        "references/REFERENCE.md",
        "assets/template.txt",
        "scripts/check.py",
    ]


def test_load_repository_skill_returns_error_for_missing_skill(tmp_path: Path) -> None:
    _make_skill(tmp_path, "existing-skill")

    with _with_allowed_path(tmp_path):
        result = load_repository_skill(str(tmp_path), "missing-skill")

    assert "Skill not found" in result["error"]  # nosec


def test_load_repository_skill_truncates_large_skill_file(tmp_path: Path) -> None:
    _make_skill(tmp_path, "large-skill", body="x" * (70 * 1024))

    with _with_allowed_path(tmp_path):
        result = load_repository_skill(str(tmp_path), "large-skill")

    assert "content truncated" in result["instructions"]  # nosec
    assert len(result["instructions"]) < 70 * 1024  # nosec


def test_load_repository_skill_resource_reads_one_file(tmp_path: Path) -> None:
    skill_dir = _make_skill(tmp_path, "repo-style")
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "REFERENCE.md").write_text("Detailed reference.")

    with _with_allowed_path(tmp_path):
        result = load_repository_skill_resource(
            str(tmp_path),
            "repo-style",
            "references/REFERENCE.md",
        )

    assert result["name"] == "repo-style"  # nosec
    assert result["resource_path"] == "references/REFERENCE.md"  # nosec
    assert result["content"] == "Detailed reference."  # nosec


def test_load_repository_skill_resource_rejects_path_traversal(tmp_path: Path) -> None:
    _make_skill(tmp_path, "repo-style")

    with _with_allowed_path(tmp_path):
        result = load_repository_skill_resource(
            str(tmp_path),
            "repo-style",
            "../../etc/passwd",
        )

    assert "Access denied" in result["error"]  # nosec


def test_load_repository_skill_resource_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    skill_dir = _make_skill(tmp_path, "repo-style")
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "outside.txt").symlink_to(outside)

    with _with_allowed_path(tmp_path):
        result = load_repository_skill_resource(
            str(tmp_path),
            "repo-style",
            "references/outside.txt",
        )

    assert "Access denied" in result["error"]  # nosec


def test_load_repository_skill_resource_truncates_large_resource(
    tmp_path: Path,
) -> None:
    skill_dir = _make_skill(tmp_path, "repo-style")
    (skill_dir / "references").mkdir()
    (skill_dir / "references" / "BIG.md").write_text("x" * (70 * 1024))

    with _with_allowed_path(tmp_path):
        result = load_repository_skill_resource(
            str(tmp_path),
            "repo-style",
            "references/BIG.md",
        )

    assert "content truncated" in result["content"]  # nosec
    assert result["size"] == 70 * 1024  # nosec
