"""Guard discovery agent instruction against ADK session-state brace crashes."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_PROMPT = (
    Path(__file__).resolve().parents[2] / "discovery_agent" / "prompts" / "core.yaml"
)

# Placeholders replaced in discovery_agent/agent.py before LlmAgent sees the text.
_REPLACED_BY_AGENT = frozenset(
    {
        "GITHUB_USERNAME",
        "QUALITY_AUTOMATION_REPO",
        "MOBILE_APP_REPO",
        "MOBILE_TOOL_ANDROID_APP",
        "MOBILE_TOOL_IOS_APP",
        "SECONDARY_APP_REPO",
        "MOBILE_TOOL_SECONDARY_ANDROID_APP",
        "MOBILE_TOOL_SECONDARY_IOS_APP",
        "MOBILE_TOOL_SECONDARY_UPLOAD_VALID",
        "MOBILE_TOOL_SECONDARY_UPLOAD_INVALID",
        "DISCOVERY_STAGING_BASE_URL",
        "DISCOVERY_PRODUCTION_BASE_URL",
        "DISCOVERY_BUG_REPORT_REPO",
        "DISCOVERY_APP_FIX_REPO",
        "DISCOVERY_AUTO_FIX_ENABLED",
        "DISCOVERY_AUTO_FIX_ALLOWED_REPOS",
        "DISCOVERY_AUTO_FIX_HUB_REPO",
        "DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS",
        "WEB_QUALITY_CHECK_SHARED_WORKFLOW_DOC_URL",
        "CI_MODE_BLOCK",
    }
)


def _adk_session_identifiers(text: str) -> set[str]:
    """Names ADK inject_session_state would treat as required session keys."""
    found: set[str] = set()
    for match in re.finditer(r"\{+[^{}]*}+", text):
        name = match.group().lstrip("{").rstrip("}").strip()
        if name.endswith("?"):
            name = name.removesuffix("?")
        if name.startswith("artifact."):
            continue
        parts = name.split(":")
        if len(parts) == 1 and name.isidentifier():
            found.add(name)
        elif len(parts) == 2 and parts[1].isidentifier():
            found.add(name)
    return found


def test_core_instruction_has_no_unreplaced_adk_session_vars() -> None:
    """Bare {page} etc. crash ADK with Context variable not found."""
    data = yaml.safe_load(_PROMPT.read_text(encoding="utf-8"))
    instruction = data["agent_instruction"]
    for key in _REPLACED_BY_AGENT:
        instruction = instruction.replace("{" + key + "}", "x")
    leftover = _adk_session_identifiers(instruction) - _REPLACED_BY_AGENT
    assert not leftover, (  # nosec
        f"Would crash ADK inject_session_state: {sorted(leftover)}"
    )


def test_core_instruction_forbids_hardcoded_app_urls() -> None:
    """Exploration must open the starting page only, then follow page hyperlinks."""
    data = yaml.safe_load(_PROMPT.read_text(encoding="utf-8"))
    instruction = data["agent_instruction"]
    assert "Never hardcode application URLs" in instruction  # nosec
    assert "starting page" in instruction  # nosec
    assert "hyperlinks" in instruction  # nosec
    # Applies on both dispatch paths (Section 16 bridges to both skills).
    assert "URL rule (both paths)" in instruction  # nosec


def test_browser_and_testmu_skills_forbid_hardcoded_app_urls() -> None:
    """Both platform skills must carry the starting-page-only URL rule."""
    root = Path(__file__).resolve().parents[2] / "discovery_agent" / "skills"
    web = (root / "web-discovery" / "SKILL.md").read_text(encoding="utf-8")
    tm = (root / "testmu-testing" / "SKILL.md").read_text(encoding="utf-8")
    for text, name in ((web, "web-discovery"), (tm, "testmu-testing")):
        assert "never hardcode" in text.lower(), name  # nosec
        assert "starting page" in text.lower(), name  # nosec
        assert "hyperlink" in text.lower(), name  # nosec


def test_testmu_skill_requires_and_validates_base_url_navigation() -> None:
    """Automate specs must diagnose navigation before blaming selectors."""
    skill = (
        Path(__file__).resolve().parents[2]
        / "discovery_agent"
        / "skills"
        / "testmu-testing"
        / "SKILL.md"
    ).read_text(encoding="utf-8")

    assert 'if (!startUrl) throw new Error("BASE_URL is required' in skill  # nosec
    assert "response!.status()" in skill  # nosec
    assert 'process.env.BASE_URL ?? "/"' not in skill  # nosec
