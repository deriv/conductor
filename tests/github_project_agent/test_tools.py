"""Tests for github_project_agent tool registration."""

from __future__ import annotations

import inspect
from pathlib import Path
from unittest.mock import MagicMock

from src.tools.gh_project import GH_PROJECT_TOOLS


def test_gh_project_tools_export_expected_commands() -> None:
    names = {tool.__name__ for tool in GH_PROJECT_TOOLS}
    assert names == {
        "gh_project_list",
        "gh_project_view",
        "gh_project_field_list",
        "gh_project_item_list",
        "gh_pr_list",
        "gh_pr_view",
        "gh_pr_status",
        "gh_pr_create",
        "gh_pr_close",
        "gh_pr_link_issue",
        "gh_pr_update_description",
        "gh_pr_comment",
        "gh_project_item_add",
        "gh_project_item_create",
        "gh_project_item_edit",
        "gh_project_item_delete",
        "gh_project_item_archive",
    }


def _agent_tool_names() -> set[str]:
    from github_project_agent.tools.tool_manager import get_agent_tools

    return {
        getattr(tool, "name", None) or getattr(tool, "__name__", None)
        for tool in get_agent_tools()
    }


def test_create_github_issue_is_registered() -> None:
    """Agent must expose create_github_issue so it can file real (non-draft) issues."""
    tool_names = _agent_tool_names()
    assert "create_github_issue" in tool_names
    assert "assign_github_issue" in tool_names
    assert "list_github_issues" in tool_names
    assert "fetch_github_issue" in tool_names
    assert "list_github_labels" in tool_names
    assert "create_github_label" in tool_names
    assert "comment_on_github_issue" in tool_names
    assert "close_github_issue" in tool_names
    assert "upload_screenshot_to_github" in tool_names
    assert "search_repositories" in tool_names
    assert "gh_pr_update_description" in tool_names
    assert "gh_pr_comment" in tool_names


def test_create_github_issue_uses_project_agent_wrapper() -> None:
    from github_project_agent.tools.github_issue import (
        create_github_issue as project_impl,
    )
    from github_project_agent.tools.tool_manager import get_agent_tools

    tools_by_name = {
        getattr(tool, "name", None) or getattr(tool, "__name__", None): tool
        for tool in get_agent_tools()
    }
    assert (
        inspect.unwrap(
            tools_by_name["create_github_issue"],
            stop=lambda f: f is project_impl,
        )
        is project_impl
    )


def test_create_github_issue_rejects_disallowed_owner(monkeypatch) -> None:
    from github_project_agent.tools import github_issue

    monkeypatch.setattr(
        github_issue,
        "_owner_allowlist",
        lambda: "your-org",
    )
    called = {"value": False}

    def _should_not_run(**_kwargs: object) -> str:
        called["value"] = True
        return "should not run"

    monkeypatch.setattr(github_issue, "_create_github_issue", _should_not_run)
    result = github_issue.create_github_issue(
        owner="evil-org",
        repo="production-issues",
        title="OTP bug",
    )
    assert "not in the allowed GitHub org list" in result
    assert called["value"] is False


def test_fetch_github_issue_rejects_disallowed_owner(monkeypatch) -> None:
    from github_project_agent.tools import github_issue

    monkeypatch.setattr(github_issue, "_owner_allowlist", lambda: "your-org")
    called = {"value": False}

    def _should_not_run(**_kwargs: object) -> str:
        called["value"] = True
        return "should not run"

    monkeypatch.setattr(github_issue, "_fetch_github_issue", _should_not_run)
    result = github_issue.fetch_github_issue("evil-org", "repo", 1)
    assert "not in the allowed GitHub org list" in result
    assert called["value"] is False


def test_comment_on_github_issue_rejects_disallowed_owner(monkeypatch) -> None:
    from github_project_agent.tools import github_issue

    monkeypatch.setattr(github_issue, "_owner_allowlist", lambda: "your-org")
    called = {"value": False}

    def _should_not_run(**_kwargs: object) -> str:
        called["value"] = True
        return "should not run"

    monkeypatch.setattr(github_issue, "_comment_on_github_issue", _should_not_run)
    result = github_issue.comment_on_github_issue("evil-org", "repo", 1, "hello")
    assert "not in the allowed GitHub org list" in result
    assert called["value"] is False


def test_search_repositories_rejects_disallowed_owner(monkeypatch) -> None:
    from github_project_agent.tools import github_issue

    monkeypatch.setattr(github_issue, "_owner_allowlist", lambda: "your-org")
    called = {"value": False}

    def _should_not_run(**_kwargs: object) -> str:
        called["value"] = True
        return "should not run"

    monkeypatch.setattr(github_issue, "_search_repositories", _should_not_run)
    result = github_issue.search_repositories("orders", owner="evil-org")
    assert "not in the allowed GitHub org list" in result
    assert called["value"] is False


def test_search_repositories_defaults_owner(monkeypatch) -> None:
    from github_project_agent.tools import github_issue

    monkeypatch.setattr(github_issue, "_owner_allowlist", lambda: "your-org")
    monkeypatch.setattr(
        github_issue.settings, "GITHUB_PROJECT_AGENT_DEFAULT_OWNER", "your-org"
    )
    mock_search = MagicMock(return_value="[]")
    monkeypatch.setattr(github_issue, "_search_repositories", mock_search)
    result = github_issue.search_repositories("orders")
    assert result == "[]"
    mock_search.assert_called_once_with(
        query="orders",
        limit=10,
        include_forks="true",
        owner="your-org",
    )


def test_create_github_issue_forwards_screenshot_paths(monkeypatch) -> None:
    from github_project_agent.tools import github_issue

    monkeypatch.setattr(github_issue, "_owner_allowlist", lambda: "your-org")
    mock_create = MagicMock(return_value='{"issue_number": 1}')
    monkeypatch.setattr(github_issue, "_create_github_issue", mock_create)
    paths = ["/tmp/shot.png"]
    result = github_issue.create_github_issue(
        owner="your-org",
        repo="production-issues",
        title="OTP bug",
        screenshot_paths=paths,
    )
    assert result == '{"issue_number": 1}'
    mock_create.assert_called_once_with(
        owner="your-org",
        repo="production-issues",
        title="OTP bug",
        body="",
        labels=None,
        assignees=None,
        screenshot_paths=paths,
    )


def test_assign_github_issue_rejects_disallowed_owner(monkeypatch) -> None:
    from github_project_agent.tools import github_issue

    monkeypatch.setattr(github_issue, "_owner_allowlist", lambda: "your-org")
    called = {"value": False}

    def _should_not_run(**_kwargs: object) -> str:
        called["value"] = True
        return "should not run"

    monkeypatch.setattr(github_issue, "_assign_github_issue", _should_not_run)
    result = github_issue.assign_github_issue(
        "evil-org", "repo", 1, assignees="example-user"
    )
    assert "not in the allowed GitHub org list" in result
    assert called["value"] is False


def test_assign_github_issue_forwards_to_shared_helper(monkeypatch) -> None:
    from github_project_agent.tools import github_issue

    monkeypatch.setattr(github_issue, "_owner_allowlist", lambda: "your-org")
    mock_assign = MagicMock(return_value='{"issue_number": 1352}')
    monkeypatch.setattr(github_issue, "_assign_github_issue", mock_assign)
    result = github_issue.assign_github_issue(
        owner="your-org",
        repo="skillssue",
        issue_number=1352,
        assignees="example-user",
        labels="bug",
    )
    assert result == '{"issue_number": 1352}'
    mock_assign.assert_called_once_with(
        owner="your-org",
        repo="skillssue",
        issue_number=1352,
        assignees="example-user",
        labels="bug",
    )


def test_prompt_documents_real_issue_flow() -> None:
    from github_project_agent.prompts.load_prompt import (
        load_github_project_agent_prompt,
    )

    prompt = load_github_project_agent_prompt(
        Path("github_project_agent/prompts/agent_prompt.yaml")
    )
    instruction = prompt.agent_instruction
    assert "create_github_issue" in instruction
    assert "assign_github_issue" in instruction
    assert "list_github_issues" in instruction
    assert "fetch_github_issue" in instruction
    assert "comment_on_github_issue" in instruction
    assert "close_github_issue" in instruction
    assert "screenshot_paths" in instruction
    assert "search_repositories" in instruction
    assert "gh_pr_link_issue" in instruction
    assert "gh_pr_update_description" in instruction
    assert "gh_pr_comment" in instruction
    assert "not a real repo issue" in instruction or "draft" in instruction.lower()
