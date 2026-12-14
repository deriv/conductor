"""Unit tests for the Issue-to-Spec classifier's JSON parsing and fail-closed behavior."""

from __future__ import annotations

import pytest

from scripts.issue_to_pr.preflight import IssueContext
from scripts.issue_to_pr.spec_classifier import (
    _SYSTEM_PROMPT,
    classify_issue_for_spec,
    parse_spec_classification,
)


def _issue(*, title: str = "Add dark mode", body: str = "") -> IssueContext:
    return IssueContext(
        repository="owner/repo",
        number=7,
        title=title,
        body=body,
        state="open",
        html_url="https://github.com/owner/repo/issues/7",
        labels=["create-spec"],
        default_branch="main",
    )


def test_parse_spec_classification_true() -> None:
    text = (
        '{"should_create_spec": true, "confidence": 0.9, '
        '"reason": "New feature requiring design.", '
        '"suggested_change_name": "add-dark-mode"}'
    )
    result = parse_spec_classification(text)
    assert result.should_create_spec is True
    assert result.confidence == pytest.approx(0.9)
    assert result.suggested_change_name == "add-dark-mode"


def test_parse_spec_classification_false() -> None:
    text = (
        '{"should_create_spec": false, "confidence": 0.8, '
        '"reason": "Not actionable: this is a question, not a change request."}'
    )
    result = parse_spec_classification(text)
    assert result.should_create_spec is False
    assert "question" in result.reason.lower()
    assert result.suggested_change_name == ""


def test_classifier_prompt_requires_spec_for_any_code_change() -> None:
    """Small bug fixes must go through spec, not Issue-to-PR."""
    prompt = " ".join(_SYSTEM_PROMPT.lower().split())
    assert "bug fix" in prompt
    assert "size does not matter" in prompt
    assert "issue-to-pr is not a shortcut" in prompt
    assert "only when the issue is not actionable" in prompt
    assert "direct implementation pr" not in prompt


def test_parse_spec_classification_ignores_surrounding_prose() -> None:
    text = 'Sure, here is my answer:\n{"should_create_spec": true, "confidence": 1.4}\nThanks.'
    result = parse_spec_classification(text)
    assert result.should_create_spec is True
    # Confidence is clamped into [0, 1].
    assert result.confidence == pytest.approx(1.0)


def test_parse_spec_classification_recovers_from_trailing_brace_after_object() -> None:
    """A well-formed object followed by text containing its own brace (e.g. a
    trailing example) must still parse — a single greedy regex match can span
    past the real object's closing brace and produce invalid JSON here."""
    text = (
        '{"should_create_spec": true, "confidence": 0.7, "reason": "Adds a new component."}'
        '\n\nFor reference, a similar payload looks like {"key": "value"}.'
    )
    result = parse_spec_classification(text)
    assert result.should_create_spec is True
    assert result.confidence == pytest.approx(0.7)


def test_parse_spec_classification_fails_closed_on_garbage() -> None:
    result = parse_spec_classification("not json at all")
    assert result.should_create_spec is False
    assert "no parseable json" in result.reason.lower()


def test_parse_spec_classification_fails_closed_on_non_object() -> None:
    result = parse_spec_classification('{"foo": [1, 2, 3]} extra {not json}')
    # First greedy JSON-object match should still parse to a dict; malformed
    # trailing content must not raise.
    result2 = parse_spec_classification("[1, 2, 3]")
    assert result2.should_create_spec is False


@pytest.mark.asyncio
async def test_classify_issue_for_spec_calls_llm_and_parses(monkeypatch) -> None:
    captured: dict = {}

    async def fake_acompletion_content(*, model, messages, temperature):
        captured["model"] = model
        captured["messages"] = messages
        captured["temperature"] = temperature
        return '{"should_create_spec": true, "confidence": 0.75, "reason": "ok"}'

    monkeypatch.setattr(
        "scripts.issue_to_pr.spec_classifier.auxiliary_acompletion_content",
        fake_acompletion_content,
    )

    result = await classify_issue_for_spec(
        _issue(), model="claude-sonnet-5", temperature=0.0
    )

    assert result.should_create_spec is True
    assert captured["model"] == "claude-sonnet-5"
    assert captured["temperature"] == 0.0
    assert any("owner/repo" in m["content"] for m in captured["messages"])
    system = " ".join(
        next(m["content"] for m in captured["messages"] if m["role"] == "system")
        .lower()
        .split()
    )
    assert "size does not matter" in system
    assert "issue-to-pr is not a shortcut" in system
