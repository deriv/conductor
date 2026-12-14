"""Behavioral regressions for exact Planner evidence preservation."""

from copy import deepcopy
from unittest.mock import MagicMock

from google.adk.models.llm_request import LlmRequest
from google.genai import types

from spec_agent.callbacks.ci_loop_guard import compact_unattended_planner_context


def read(body, path="/tmp/spec.md", start_line=1):
    return types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    name="read_text_file",
                    response={
                        "path": path,
                        "content": body,
                        "read_start_line": start_line,
                    },
                )
            )
        ],
    )


def test_unique_requirements_and_code_stay_exact_after_many_turns():
    body = (
        "intro\n" * 1000
        + "### Requirement: Permissions\nSHALL deny suspended accounts\n#### Scenario: Suspended\nWHEN suspended THEN return 403\n"
        + "tail\n" * 1000
    )
    original = read(body)
    req = LlmRequest(
        contents=[deepcopy(original)]
        + [
            types.Content(role="model", parts=[types.Part(text="research")])
            for _ in range(40)
        ]
    )
    assert compact_unattended_planner_context(MagicMock(state={}), req) is None
    assert req.contents[0] == original


def test_only_exact_duplicates_are_removed_and_latest_full_copy_survives():
    body = "requirement detail\n" * 1000
    latest = read(body)
    changed = read(body + "new constraint")
    different_range = read(body, start_line=50)
    req = LlmRequest(contents=[read(body), changed, different_range, deepcopy(latest)])
    compact_unattended_planner_context(MagicMock(state={}), req)
    assert (
        req.contents[0]
        .parts[0]
        .function_response.response["duplicate_of_later_response"]
    )
    assert req.contents[1] == changed
    assert req.contents[2] == different_range
    assert req.contents[3] == latest


def test_request_rebuild_deduplicates_again_without_dangling_reference():
    original = [read("data\n" * 2000), read("data\n" * 2000)]
    for _ in range(3):
        req = LlmRequest(contents=deepcopy(original))
        compact_unattended_planner_context(MagicMock(state={}), req)
        assert req.contents[1] == original[1]
    req = LlmRequest(contents=[deepcopy(original[0])])
    compact_unattended_planner_context(MagicMock(state={}), req)
    assert req.contents[0] == original[0]


def test_successful_business_context_redirect_text_never_stops_research():
    content = types.Content(
        role="user",
        parts=[
            types.Part(
                function_response=types.FunctionResponse(
                    name="fetch_business_context",
                    response={"result": "301 redirects must preserve authentication"},
                )
            )
        ],
    )
    req = LlmRequest(contents=[deepcopy(content)])
    assert compact_unattended_planner_context(MagicMock(state={}), req) is None
    assert req.contents == [content]
