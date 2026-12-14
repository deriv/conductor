"""Tests for issue-to-PR GitHub Actions CI mode helpers."""

from __future__ import annotations

from pathlib import Path

from src.utils.issue_to_pr_ci_mode import ci_mode_operating_rules, is_ci_mode


def test_is_ci_mode_false_by_default(monkeypatch) -> None:
    monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
    assert is_ci_mode() is False
    assert ci_mode_operating_rules() == ""


def test_is_ci_mode_true_when_set(monkeypatch) -> None:
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")
    assert is_ci_mode() is True
    rules = ci_mode_operating_rules()
    assert "PRE-AUTHORIZED" in rules
    assert "create_pull_request" in rules
    assert "update_pull_request_description" in rules
    assert "review-fix loop" in rules
    assert "push_files" in rules
    assert "Never fork the repository" in rules
    assert "Fork the repository" not in rules
    assert "still goes through the OpenSpec lifecycle" in rules


def test_agent_prompt_keeps_openspec_for_every_issue() -> None:
    prompt = Path("issue_to_pr_agent/prompts/agent_prompt.yaml").read_text()

    assert "Every request goes through the OpenSpec lifecycle" in prompt
    assert "spec-standard" in prompt
    assert "code-to-spec" in prompt
    assert "convert-spec" in prompt
    assert "Simple fix:" not in prompt
    assert "dispatch_code_review" not in prompt
    assert "get_pull_request_diff" in prompt
    assert "trigger_issue_to_pr_ci" in prompt
