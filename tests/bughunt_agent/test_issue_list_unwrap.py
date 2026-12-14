"""Tests for IssueList LiteLLM/ADK envelope unwrapping."""

from __future__ import annotations

from bughunt_agent.schemas.issue import IssueList, unwrap_issue_list_payload


def _empty_ok(payload) -> None:
    result = IssueList.model_validate(payload)
    assert result.issues == []


def test_unwrap_params_envelope() -> None:
    _empty_ok({"params": {"issues": []}})


def test_unwrap_parameters_envelope() -> None:
    _empty_ok({"parameters": {"issues": []}})


def test_unwrap_query_envelope() -> None:
    _empty_ok({"query": {"issues": []}})


def test_unwrap_double_encoded_issues_string() -> None:
    _empty_ok({"issues": '{"issues": []}'})


def test_unwrap_function_name_tool_call() -> None:
    _empty_ok(
        {
            "$FUNCTION_NAME": "IssueList",
            "params": {"issues": []},
        }
    )


def test_unwrap_bare_json_string() -> None:
    _empty_ok('{"params": {"issues": []}}')


def test_unwrap_bare_list() -> None:
    assert unwrap_issue_list_payload([]) == {"issues": []}
    _empty_ok([])


def test_unwrap_preserves_real_issues() -> None:
    issue = {
        "bug_name": "Crash on upload",
        "bug_domain": "web",
        "category": "functional",
        "description": "Upload fails",
        "status": "to_do",
        "confidence": "high",
        "source": {
            "timestamp": "2026-07-23T00:00:00Z",
            "sender": "@dave",
        },
        "labels": "task_core_automation",
        "priority": "P1",
    }
    result = IssueList.model_validate({"params": {"issues": [issue]}})
    assert len(result.issues) == 1
    assert result.issues[0].bug_name == "Crash on upload"
