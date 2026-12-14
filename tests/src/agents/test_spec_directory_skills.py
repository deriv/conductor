"""Vendored your-org/v1 skills from spec-directory load and substitute."""

from pathlib import Path

from google.adk.skills import load_skill_from_dir

from src.config.settings import settings
from src.tools.bundles import build_skill_toolset

_SKILLS_DIR = Path(__file__).resolve().parents[3] / "src" / "agents" / "skills"


def test_spec_directory_skill_files_load() -> None:
    for name in settings.SPEC_DIRECTORY_SKILL_NAMES:
        skill = load_skill_from_dir(_SKILLS_DIR / name)
        assert skill.name == name
        assert skill.instructions
        assert (_SKILLS_DIR / name / "SKILL.md").is_file()


def test_spec_directory_repo_placeholder_is_substituted() -> None:
    toolset = build_skill_toolset(
        _SKILLS_DIR, list(settings.SPEC_DIRECTORY_SKILL_NAMES)
    )
    for name in settings.SPEC_DIRECTORY_SKILL_NAMES:
        text = toolset._skills[name].instructions  # noqa: SLF001
        assert "{SPEC_DIRECTORY_REPO}" not in text
        assert settings.SPEC_DIRECTORY_REPO in text


def test_coder_subset_is_standard_only() -> None:
    assert settings.SPEC_CODER_SPEC_DIRECTORY_SKILL_NAMES == ["spec-standard"]
    assert set(settings.SPEC_CODER_SPEC_DIRECTORY_SKILL_NAMES) <= set(
        settings.SPEC_DIRECTORY_SKILL_NAMES
    )
