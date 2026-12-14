"""Issue-to-PR unattended tool profile tests."""

from issue_to_pr_agent.tools.tool_manager import get_agent_tools


def _names(*, include_slack_surface: bool) -> set[str]:
    return {
        getattr(tool, "name", getattr(tool, "__name__", ""))
        for tool in get_agent_tools(include_slack_surface=include_slack_surface)
    }


def test_unattended_profile_keeps_coding_tools_without_slack_surface() -> None:
    names = _names(include_slack_surface=False)

    assert {
        "clone_repository",
        "write_file",
        "run_command",
        "create_pull_request",
        "fetch_github_issue",
        "get_current_date",
    } <= names
    assert {
        "fetch_clickup_task_description",
        "fetch_slack_thread",
        "generate_and_send_chart",
        "generate_and_send_card",
        "generate_pdf_report",
        "slack_research_agent",
    }.isdisjoint(names)
