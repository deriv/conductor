"""Skill instruction placeholder substitution."""

from pathlib import Path

from src.config.settings import settings
from src.tools.bundles import _skill_placeholder_values, build_skill_toolset

_SKILLS_DIR = Path(__file__).resolve().parents[3] / "discovery_agent" / "skills"


def _skill_text_blobs(skill: object) -> list[tuple[str, str]]:
    """Collect every string surface that should receive settings substitution."""
    blobs: list[tuple[str, str]] = []
    frontmatter = getattr(skill, "frontmatter", None)
    if frontmatter is not None:
        for field_name in ("description", "compatibility", "license", "allowed_tools"):
            value = getattr(frontmatter, field_name, None)
            if isinstance(value, str) and value:
                blobs.append((f"frontmatter.{field_name}", value))
    instructions = getattr(skill, "instructions", None)
    if isinstance(instructions, str):
        blobs.append(("instructions", instructions))
    resources = getattr(skill, "resources", None)
    if resources is None:
        return blobs
    for kind in ("references", "assets"):
        items = getattr(resources, kind, None) or {}
        for name, content in items.items():
            if isinstance(content, str):
                blobs.append((f"{kind}/{name}", content))
    for name, script in (getattr(resources, "scripts", None) or {}).items():
        src = getattr(script, "src", None)
        if isinstance(src, str):
            blobs.append((f"scripts/{name}", src))
    return blobs


def test_github_skill_repo_placeholders_are_substituted() -> None:
    toolset = build_skill_toolset(_SKILLS_DIR, ["github"])
    github = toolset._skills["github"]
    assert "{QUALITY_AUTOMATION_REPO}" not in github.instructions
    assert "{MOBILE_APP_REPO}" not in github.instructions
    assert "{HOME_APP_REPO_NAME}" not in github.instructions
    assert settings.QUALITY_AUTOMATION_REPO in github.instructions
    assert settings.MOBILE_APP_REPO in github.instructions


def test_mobile_discovery_skill_app_placeholders_are_substituted() -> None:
    toolset = build_skill_toolset(_SKILLS_DIR, ["mobile-discovery"])
    skill = toolset._skills["mobile-discovery"]
    assert "{MOBILE_TOOL_ANDROID_APP}" not in skill.instructions
    assert "{MOBILE_TOOL_IOS_APP}" not in skill.instructions
    assert "{MOBILE_TOOL_SECONDARY_ANDROID_APP}" not in skill.instructions
    assert "{MOBILE_TOOL_SECONDARY_IOS_APP}" not in skill.instructions
    assert "{MOBILE_TOOL_SECONDARY_UPLOAD_VALID}" not in skill.instructions
    assert "{MOBILE_TOOL_SECONDARY_UPLOAD_INVALID}" not in skill.instructions
    assert settings.MOBILE_TOOL_ANDROID_APP in skill.instructions
    assert settings.MOBILE_TOOL_IOS_APP in skill.instructions
    assert settings.MOBILE_TOOL_SECONDARY_ANDROID_APP in skill.instructions
    assert settings.MOBILE_TOOL_SECONDARY_IOS_APP in skill.instructions
    assert settings.MOBILE_TOOL_SECONDARY_UPLOAD_VALID in skill.instructions
    assert settings.MOBILE_TOOL_SECONDARY_UPLOAD_INVALID in skill.instructions
    assert "mobile_tool" in skill.instructions
    assert "product:native-mobile-app" in skill.instructions
    assert "product:secondary-mobile-app" in skill.instructions
    assert "{SECONDARY_APP_REPO}" not in skill.instructions
    assert settings.SECONDARY_APP_REPO in skill.instructions


def test_testmu_skill_repo_placeholders_are_substituted() -> None:
    toolset = build_skill_toolset(_SKILLS_DIR, ["testmu-testing"])
    skill = toolset._skills["testmu-testing"]
    assert "{QUALITY_AUTOMATION_REPO}" not in skill.instructions
    assert "{MOBILE_APP_REPO}" not in skill.instructions
    assert "{HOME_APP_REPO_NAME}" not in skill.instructions
    assert "{MOBILE_TOOL_ANDROID_APP}" not in skill.instructions
    assert "{MOBILE_TOOL_IOS_APP}" not in skill.instructions
    assert "{MOBILE_TOOL_SECONDARY_ANDROID_APP}" not in skill.instructions
    assert "{SECONDARY_APP_REPO}" not in skill.instructions
    assert "{SECONDARY_APP_REPO}" not in skill.description
    # Non-empty settings values should appear in the instructions
    if settings.QUALITY_AUTOMATION_REPO:
        assert settings.QUALITY_AUTOMATION_REPO in skill.instructions
        assert settings.QUALITY_AUTOMATION_REPO in skill.description
    if settings.MOBILE_APP_REPO:
        assert settings.MOBILE_APP_REPO in skill.instructions
        assert settings.MOBILE_APP_REPO in skill.description
    if settings.SECONDARY_APP_REPO:
        assert settings.SECONDARY_APP_REPO in skill.instructions
        assert settings.SECONDARY_APP_REPO in skill.description
    # Mobile app identifiers should NOT appear in testmu-testing (only in mobile-discovery)
    if settings.MOBILE_TOOL_ANDROID_APP:
        assert settings.MOBILE_TOOL_ANDROID_APP not in skill.instructions
    if settings.MOBILE_TOOL_IOS_APP:
        assert settings.MOBILE_TOOL_IOS_APP not in skill.instructions
    if settings.MOBILE_TOOL_SECONDARY_ANDROID_APP:
        assert settings.MOBILE_TOOL_SECONDARY_ANDROID_APP not in skill.instructions
    if settings.MOBILE_TOOL_SECONDARY_IOS_APP:
        assert settings.MOBILE_TOOL_SECONDARY_IOS_APP not in skill.instructions


def test_playwright_generator_skill_repo_placeholders_are_substituted() -> None:
    toolset = build_skill_toolset(_SKILLS_DIR, ["playwright-generator"])
    skill = toolset._skills["playwright-generator"]
    assert "{QUALITY_AUTOMATION_REPO}" not in skill.instructions
    assert "{MOBILE_APP_REPO}" not in skill.instructions
    assert "{HOME_APP_REPO_NAME}" not in skill.instructions
    assert settings.QUALITY_AUTOMATION_REPO in skill.instructions
    assert settings.MOBILE_APP_REPO in skill.instructions


def test_quality_automation_knowledge_skill_repo_placeholder_is_substituted() -> None:
    toolset = build_skill_toolset(_SKILLS_DIR, ["quality-automation-knowledge"])
    skill = toolset._skills["quality-automation-knowledge"]
    assert "{QUALITY_AUTOMATION_REPO}" not in skill.instructions
    assert "{QUALITY_AUTOMATION_REPO}" not in skill.description
    assert settings.QUALITY_AUTOMATION_REPO in skill.instructions
    assert settings.QUALITY_AUTOMATION_REPO in skill.description


def test_all_discovery_skills_have_no_unresolved_settings_placeholders() -> None:
    """Every known settings placeholder must be resolved on every skill surface."""
    names = sorted(
        str(p.relative_to(_SKILLS_DIR).parent) for p in _SKILLS_DIR.glob("**/SKILL.md")
    )
    toolset = build_skill_toolset(_SKILLS_DIR, names)
    placeholders = tuple(_skill_placeholder_values())
    leftover: list[str] = []
    for name, skill in toolset._skills.items():
        for where, text in _skill_text_blobs(skill):
            for placeholder in placeholders:
                if placeholder in text:
                    leftover.append(f"{name}:{where}:{placeholder}")
    assert leftover == [], "unresolved settings placeholders:\n" + "\n".join(leftover)
