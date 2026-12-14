"""AGENT_NAME_MAP is derived from AGENT_REGISTRY."""

from src.config.agent_registry import build_agent_name_map


def test_build_agent_name_map_includes_issue_to_pr_and_discovery() -> None:
    mapping = build_agent_name_map()
    assert mapping["issue_to_pr_agent"] == "issue_to_pr"  # nosec
    assert mapping["discovery_agent"] == "web_quality_automation_engineer"  # nosec
    assert mapping["web_quality_automation_engineer"] == (
        "web_quality_automation_engineer"
    )  # nosec
    assert mapping["spec_coder_agent"] == "spec_coder"  # nosec
    assert mapping["security_review_agent"] == "security_reviewer"  # nosec
