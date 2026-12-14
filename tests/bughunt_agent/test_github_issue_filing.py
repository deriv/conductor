"""Tests for bughunt_agent's GitHub-first tool wiring."""

from src.config.settings import settings


def _tools_by_name() -> dict:
    from bughunt_agent.tools.tool_manager import get_agent_tools

    return {
        getattr(tool, "name", None) or getattr(tool, "__name__", None): tool
        for tool in get_agent_tools()
    }


def test_github_first_tools_are_registered_without_supabase_writes() -> None:
    tools = _tools_by_name()

    assert "extract_bughunt_issues" in tools
    assert "create_github_issue" in tools  # explicit ad-hoc filing only
    assert "list_github_labels" in tools
    assert "create_github_label" in tools
    assert "upload_screenshot_to_github" in tools
    assert "save_slack_image" in tools
    assert "list_bughunt_tasks" in tools  # legacy reads remain
    assert "read_bughunt_issues" in tools
    assert "persist_bughunt_tasks" not in tools
    assert "create_bughunt_task" not in tools
    assert "update_bughunt_task" not in tools
    assert "bughunt_issue_extractor" not in tools


def test_standalone_create_github_issue_is_a_thin_passthrough(monkeypatch) -> None:
    from bughunt_agent.tools import github_issue

    captured = {}

    def fake_create(**kwargs):
        captured.update(kwargs)
        return '{"html_url":"https://github.com/org/repo/issues/42"}'

    monkeypatch.setattr(github_issue, "_create_github_issue", fake_create)

    result = github_issue.create_github_issue(
        owner="org",
        repo="repo",
        title="One-off issue",
        body="Details",
        labels=["bug"],
    )

    assert "issues/42" in result
    assert captured["title"] == "One-off issue"
    assert captured["labels"] == ["bug"]


def test_build_instruction_injects_issue_repo(monkeypatch) -> None:
    from bughunt_agent.agent import _build_instruction

    monkeypatch.setattr(settings, "BUGHUNT_ISSUE_REPO", "acme-org/acme-repo")
    assert (
        _build_instruction("File bugs in {bughunt_issue_repo}.")
        == "File bugs in acme-org/acme-repo."
    )


def test_agent_prompt_defines_atomic_github_first_flow() -> None:
    from bughunt_agent.agent import root_agent

    instruction = root_agent.instruction
    assert settings.BUGHUNT_ISSUE_REPO in instruction
    assert "GitHub Issues" in instruction
    assert "source of truth" in instruction
    assert "extract_bughunt_issues" in instruction
    assert "Do not repeat its filing work" in instruction
    assert "read-only legacy archive" in instruction
    assert "save_slack_image" in instruction
    assert "upload_screenshot_to_github" in instruction
    assert "persist_bughunt_tasks" not in instruction


def test_agent_prompt_preserves_pii_and_slack_posting_guards() -> None:
    from bughunt_agent.agent import root_agent

    instruction = root_agent.instruction
    assert "Never include email addresses" in instruction
    assert "mandatory before every `slack_send_message` call." in instruction
    assert "exact message text" in instruction
    assert "Wait for explicit approval" in instruction
    # The approval waiver is keyed off runner-seeded state, so it must still be
    # an unresolved placeholder here rather than baked in at import.
    assert "{_cron_unattended?}" in instruction
