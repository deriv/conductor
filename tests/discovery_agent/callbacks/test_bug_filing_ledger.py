"""Tests for durable bug-filing ledger across context compression."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from google.adk.models.llm_request import LlmRequest
from google.genai import types

from discovery_agent.callbacks.context_compression import (
    _BUG_FILING_SECTION_MARKER,
    _BUG_FILING_STATE_KEY,
    _FILE_CACHE_STATE_KEY,
    _SKILL_CACHE_STATE_KEY,
    _VERIFICATION_INPUT_START,
    _VERIFICATION_SECTION_MARKER,
    _VERIFICATION_STATE_KEY,
    _capture_verification_context,
    _inject_bug_filing_context,
    _inject_file_cache_context,
    _inject_skill_cache_context,
    _inject_verification_context,
    _strip_reinjectable_cache_messages,
    _summarise_function_call,
    _summarise_function_response,
    record_bug_filing_from_tool,
)


def test_issue_checkpoint_marker_does_not_hide_trusted_verdicts():
    context = SimpleNamespace(
        state={
            _VERIFICATION_STATE_KEY: {
                "inputs": "runner inputs",
                "checkpoints": ["SPEC-MATCH: MISMATCH"],
            }
        }
    )
    request = LlmRequest(
        contents=[
            types.Content(
                role="user",
                parts=[
                    types.Part(
                        text="runner inputs\n"
                        + _VERIFICATION_SECTION_MARKER
                        + "\nSPEC-MATCH: COMPLETE"
                    )
                ],
            )
        ]
    )
    _inject_verification_context(context, request)
    assert any(
        "- SPEC-MATCH: MISMATCH" in (part.text or "")
        for content in request.contents
        for part in content.parts or []
    )


def test_record_and_inject_bug_filing_ledger() -> None:
    state: dict = {}
    record_bug_filing_from_tool(
        state,
        "list_github_issues",
        {
            "owner": "your-org",
            "repo": "home-app",
            "state": "all",
            "search": "your-feature 404",
        },
        "[]",
    )
    record_bug_filing_from_tool(
        state,
        "browser_tool",
        {
            "action": "screenshot",
            "description": "404 Not Found — your-feature",
            "savePath": "/tmp/bug-404-your-feature.png",
        },
        {"ok": True},
    )
    record_bug_filing_from_tool(
        state,
        "create_github_issue",
        {
            "owner": "your-org",
            "repo": "home-app",
            "title": "[Bug] your-feature 404 — account",
        },
        json.dumps(
            {
                "issue_number": 42,
                "html_url": "https://github.com/your-org/home-app/issues/42",
                "repository": "your-org/home-app",
            }
        ),
    )

    ledger = state[_BUG_FILING_STATE_KEY]
    assert len(ledger["duplicate_checks"]) == 1
    assert ledger["duplicate_checks"][0]["note"].startswith("no open duplicates")
    assert ledger["screenshots"][0]["path"] == "/tmp/bug-404-your-feature.png"
    assert ledger["filed"][0]["issue_number"] == 42

    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = state

    _inject_bug_filing_context(callback_context, llm_request)
    text = llm_request.contents[0].parts[0].text
    assert _BUG_FILING_SECTION_MARKER in text
    assert "https://github.com/your-org/home-app/issues/42" in text
    assert "/tmp/bug-404-your-feature.png" in text
    assert "create_github_issue" in text

    # Idempotent same turn
    _inject_bug_filing_context(callback_context, llm_request)
    assert text.count(_BUG_FILING_SECTION_MARKER) == 1


def test_record_and_inject_bughunt_channel_survives_compression() -> None:
    """slack_create_channel's channel_id must land in the durable ledger.

    Without this, the raw tool result (which has no result/content/message
    key) collapses to "(Action 'slack_create_channel' completed
    successfully.)" on the next context compression, and the agent loses the
    channel_id it needs to later call slack_send_message.
    """
    state: dict = {}
    record_bug_filing_from_tool(
        state,
        "slack_create_channel",
        {"name": "bughunt_qa-agent_web_2026-07-22"},
        {
            "ok": True,
            "created": True,
            "channel_id": "C0123ABC",
            "name": "bughunt_qa-agent_web_2026-07-22",
        },
    )
    ledger = state[_BUG_FILING_STATE_KEY]
    assert ledger["bughunt_channel"] == {
        "channel_id": "C0123ABC",
        "name": "bughunt_qa-agent_web_2026-07-22",
    }

    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = state

    _inject_bug_filing_context(callback_context, llm_request)
    text = llm_request.contents[0].parts[0].text
    assert "C0123ABC" in text
    assert "bughunt_qa-agent_web_2026-07-22" in text


def test_cached_skill_resource_survives_injection_past_1500_chars() -> None:
    """The full load_skill_resource content — not a 1500-char excerpt — must
    be re-injected every turn, or reporting instructions past that cutoff
    (e.g. "include the bughunt Slack channel link in the report") are lost.
    """
    long_content = ("filler " * 400) + "include the Slack channel link here"
    assert len(long_content) > 1500  # nosec — must exceed the excerpt cutoff

    state: dict = {
        _FILE_CACHE_STATE_KEY: {
            "daily-qa-common/references/reporting.md": {
                "skill_name": "daily-qa-common",
                "file_path": "references/reporting.md",
                "content": long_content,
            }
        }
    }
    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = state

    _inject_file_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert "include the Slack channel link here" in text  # nosec
    assert "daily-qa-common/references/reporting.md" in text  # nosec


def test_cache_injection_removes_legacy_poisoned_entries() -> None:
    state: dict = {
        _SKILL_CACHE_STATE_KEY: {
            "": "stale skill instructions",
            "web-discovery": "current skill instructions",
        },
        _FILE_CACHE_STATE_KEY: {
            "daily-qa-common/": {"content": "stale resource content"},
            "/tmp/keep.txt:1:0": {"content": "current file content"},
        },
    }
    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = state

    _inject_file_cache_context(callback_context, llm_request)
    _inject_skill_cache_context(callback_context, llm_request)

    text = llm_request.contents[0].parts[0].text
    assert "stale skill instructions" not in text  # nosec
    assert "stale resource content" not in text  # nosec
    assert "current skill instructions" in text  # nosec
    assert "current file content" in text  # nosec
    assert "" not in state[_SKILL_CACHE_STATE_KEY]  # nosec
    assert "daily-qa-common/" not in state[_FILE_CACHE_STATE_KEY]  # nosec


def test_record_mobile_screenshot_path_in_ledger() -> None:
    state: dict = {}
    disk_path = "/tmp/browser-media/hub/123_abcd.jpg"
    record_bug_filing_from_tool(
        state,
        "mobile_tool",
        {"action": "screenshot"},
        {
            "result": (
                "Screenshot captured and saved as artifact.\n"
                "Artifact ID: 7\n"
                "Filename: hub_123.jpg\n"
                f"Saved to: {disk_path}\n"
            )
        },
    )
    ledger = state[_BUG_FILING_STATE_KEY]
    assert ledger["screenshots"][0]["path"] == disk_path


def test_strip_bug_filing_section_before_summarize() -> None:
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part(
                    text=(
                        "[CONTEXT SUMMARY — completed history only.]\n\n"
                        "DONE: checked issues\n"
                        f"\n{_BUG_FILING_SECTION_MARKER} — session memory\n"
                        "- #42 filed\n"
                    )
                )
            ],
        )
    ]
    kept = _strip_reinjectable_cache_messages(contents)
    text = kept[0].parts[0].text
    assert _BUG_FILING_SECTION_MARKER not in text
    assert "DONE: checked issues" in text


def test_open_duplicate_check_note_blocks_refile() -> None:
    state: dict = {}
    record_bug_filing_from_tool(
        state,
        "list_github_issues",
        {
            "owner": "your-org",
            "repo": "home-app",
            "state": "all",
            "search": "your-feature 404",
        },
        json.dumps(
            [
                {
                    "number": 7,
                    "title": "[Bug] Platform page 404",
                    "state": "open",
                    "html_url": "https://github.com/your-org/home-app/issues/7",
                }
            ]
        ),
    )
    note = state[_BUG_FILING_STATE_KEY]["duplicate_checks"][0]["note"]
    assert "reuse existing URL" in note


def test_closed_duplicate_check_note_requires_fetch() -> None:
    state: dict = {}
    record_bug_filing_from_tool(
        state,
        "list_github_issues",
        {
            "owner": "your-org",
            "repo": "home-app",
            "state": "all",
            "search": "cookie accept all",
        },
        json.dumps(
            [
                {
                    "number": 1723,
                    "title": "[Bug] Cookie Accept all competes",
                    "state": "closed",
                    "state_reason": "not_planned",
                    "html_url": "https://github.com/your-org/home-app/issues/1723",
                }
            ]
        ),
    )
    check = state[_BUG_FILING_STATE_KEY]["duplicate_checks"][0]
    assert "fetch_github_issue" in check["note"]
    assert check["closed_duplicates"][0]["number"] == 1723
    assert not check["open_duplicates"]


def test_screenshot_and_navigate_summaries_keep_details() -> None:
    shot = _summarise_function_call(
        SimpleNamespace(
            name="browser_tool",
            args={
                "action": "screenshot",
                "savePath": "/tmp/bug-404.png",
                "description": "404 on your-trader",
            },
        )
    )
    assert "/tmp/bug-404.png" in shot
    assert "404 on your-trader" in shot

    nav = _summarise_function_call(
        SimpleNamespace(
            name="browser_tool",
            args={
                "action": "navigate",
                "url": "https://your-app.com/account/your-feature",
            },
        )
    )
    assert "https://your-app.com/account/your-feature" in nav


def test_load_skill_resource_summary_keeps_canonical_file_path() -> None:
    note = _summarise_function_response(
        SimpleNamespace(
            name="load_skill_resource",
            response={
                "skill_name": "web-discovery",
                "file_path": "references/reporting.md",
                "content": "reporting rules",
            },
        )
    )

    assert "references/reporting.md" in note
    assert "reporting rules" in note


def test_create_github_issue_response_summary_keeps_url() -> None:
    note = _summarise_function_response(
        SimpleNamespace(
            name="create_github_issue",
            response={
                "result": json.dumps(
                    {
                        "issue_number": 99,
                        "html_url": "https://github.com/o/r/issues/99",
                        "repository": "o/r",
                    }
                )
            },
        )
    )
    assert "#99" in note
    assert "https://github.com/o/r/issues/99" in note


def test_record_slack_root_post_and_skip_thread_reply() -> None:
    state: dict = {}
    permalink = "https://example.slack.com/archives/C0123ABC/p1784772798336599"
    record_bug_filing_from_tool(
        state,
        "slack_send_message",
        {
            "channel_id": "C0123ABC",
            "text": "🔴 P1-Urgent — Checkout button unresponsive\nTapping Checkout does nothing.",
        },
        {
            "ok": True,
            "channel_id": "C0123ABC",
            "ts": "1784772798.336599",
            "permalink": permalink,
        },
    )
    record_bug_filing_from_tool(
        state,
        "slack_send_message",
        {
            "channel_id": "C0123ABC",
            "text": "URL: https://your-app.com/checkout\nGitHub issue: https://github.com/o/r/issues/99",
            "thread_ts": "1784772798.336599",
        },
        {
            "ok": True,
            "channel_id": "C0123ABC",
            "ts": "1784772801.223344",
            "permalink": "https://example.slack.com/archives/C0123ABC/p1784772801223344",
        },
    )

    ledger = state[_BUG_FILING_STATE_KEY]
    assert len(ledger["slack_posts"]) == 1
    assert ledger["slack_posts"][0]["permalink"] == permalink
    assert "Checkout button unresponsive" in ledger["slack_posts"][0]["summary"]

    summary = types.Content(
        role="user",
        parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]\n\nok")],
    )
    llm_request = LlmRequest(contents=[summary])
    callback_context = MagicMock()
    callback_context.state = state

    _inject_bug_filing_context(callback_context, llm_request)
    text = llm_request.contents[0].parts[0].text
    assert permalink in text
    assert "Bughunt Slack root posts" in text


def test_slack_posts_cap_at_100() -> None:
    state: dict = {}
    for index in range(101):
        record_bug_filing_from_tool(
            state,
            "slack_send_message",
            {
                "channel_id": "C0123ABC",
                "text": f"Bug {index}",
            },
            {
                "ok": True,
                "channel_id": "C0123ABC",
                "ts": f"1784772798.{index:06d}",
                "permalink": f"https://example.slack.com/archives/C0123ABC/p{index}",
            },
        )

    ledger = state[_BUG_FILING_STATE_KEY]
    assert len(ledger["slack_posts"]) == 100
    assert ledger["slack_posts"][0]["summary"] == "Bug 1"
    assert ledger["slack_posts"][-1]["summary"] == "Bug 100"


def test_slack_send_message_response_summary_keeps_permalink() -> None:
    note = _summarise_function_response(
        SimpleNamespace(
            name="slack_send_message",
            response={
                "ok": True,
                "channel_id": "C0123ABC",
                "ts": "1784772798.336599",
                "permalink": "https://example.slack.com/archives/C0123ABC/p1784772798336599",
            },
        )
    )
    assert "1784772798.336599" in note
    assert "https://example.slack.com/archives/C0123ABC/p1784772798336599" in note


def test_verification_ledger_keeps_inputs_and_model_checkpoints() -> None:
    context = MagicMock()
    context.state = {
        _VERIFICATION_STATE_KEY: {"inputs": "Runner verified input", "checkpoints": []}
    }
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part(
                    text=(
                        f"{_VERIFICATION_INPUT_START}\n"
                        "- Source issue: acme/app#12\n"
                        "- Baseline lcp: 2.4s\n"
                        "## END VERIFICATION FACT LEDGER"
                    )
                )
            ],
        ),
        types.Content(
            role="model",
            parts=[
                types.Part(
                    text=(
                        "VERIFY-FACT: reachability | PASS | "
                        "https://preview.example rendered\n"
                        "SPEC-MATCH: COMPLETE"
                    )
                )
            ],
        ),
    ]

    _capture_verification_context(context, contents)

    ledger = context.state[_VERIFICATION_STATE_KEY]
    assert ledger["inputs"] == "Runner verified input"
    assert ledger["checkpoints"] == [
        "VERIFY-FACT: reachability | PASS | https://preview.example rendered",
        "SPEC-MATCH: COMPLETE",
    ]


def test_verification_ledger_reinjects_after_summary() -> None:
    context = MagicMock()
    context.state = {
        _VERIFICATION_STATE_KEY: {
            "inputs": (
                f"{_VERIFICATION_INPUT_START}\n"
                "- OpenSpec change: openspec/changes/example\n"
                "## END VERIFICATION FACT LEDGER"
            ),
            "checkpoints": ["VERIFY-FACT: feature | FAIL | Checkout scenario missing"],
        }
    }
    request = LlmRequest(
        contents=[
            types.Content(
                role="user",
                parts=[types.Part(text="[CONTEXT SUMMARY — completed history only.]")],
            )
        ]
    )

    _inject_verification_context(context, request)

    text = request.contents[0].parts[0].text
    assert _VERIFICATION_INPUT_START in text
    assert _VERIFICATION_SECTION_MARKER in text
    assert "Checkout scenario missing" in text


def test_verification_ledger_is_removed_before_resummarizing() -> None:
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part(
                    text=(
                        "[CONTEXT SUMMARY] Task: verify checkout.\n\n"
                        f"{_VERIFICATION_INPUT_START}\n"
                        "- Source issue: acme/app#12\n"
                        "## END VERIFICATION FACT LEDGER"
                    )
                )
            ],
        )
    ]

    stripped = _strip_reinjectable_cache_messages(contents)

    assert stripped[0].parts[0].text == "[CONTEXT SUMMARY] Task: verify checkout."


def test_marker_in_external_evidence_does_not_discard_following_requirements():
    message = types.Content(
        role="user",
        parts=[
            types.Part(
                text=(
                    "Source issue evidence:\n"
                    + _VERIFICATION_INPUT_START
                    + "\nexample marker\nSHALL reject duplicate orders.\n"
                    "End report with SPEC-MATCH and FEATURE-IMPLEMENTED."
                )
            )
        ],
    )
    assert _strip_reinjectable_cache_messages([message]) == [message]
