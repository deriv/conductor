"""Offline checks for the eval datasets and scoring (no model calls)."""

import json

import pytest

from evals import common
from evals.review import run as review
from evals.routing import run as routing

# ---------------------------------------------------------------- routing


def test_routing_dataset_is_valid_and_covers_every_specialist():
    cases = routing.load_cases()
    assert routing.validate_cases(cases) == []
    assert len(cases) >= 100
    _, agent_ids = routing.registry_maps()
    assert len(agent_ids) == 16
    assert agent_ids <= {c["expected_agent"] for c in cases}


def test_routing_dataset_has_read_vs_write_pairs():
    cases = {c["id"]: c for c in routing.load_cases()}
    pairs = [c for c in cases.values() if "pair" in c]
    assert pairs
    for case in pairs:
        partner = cases[case["pair"]]
        assert partner["expected_agent"] != case["expected_agent"]


def test_validate_flags_bad_labels():
    bad = [
        {"id": "x", "text": "hi", "expected_agent": "nope", "expected_auth_name": "n"},
        {
            "id": "x",
            "text": "hi",
            "expected_agent": "spec_coder_agent",
            "expected_auth_name": "spec",
        },
    ]
    problems = routing.validate_cases(bad)
    assert any("unknown expected_agent" in p for p in problems)
    assert any("duplicate id" in p for p in problems)
    assert any("!= registry" in p for p in problems)


def test_normalize_target_maps_adk_alias():
    assert routing.normalize_target("web_quality_automation_engineer") == (
        "discovery_agent"
    )
    assert routing.normalize_target(None) == routing.NO_TRANSFER


def test_routing_score_counts_strict_lenient_and_auth():
    cases = [
        {
            "id": "a",
            "text": "t",
            "expected_agent": "discovery_agent",
            "expected_auth_name": "web_quality_automation_engineer",
        },
        {
            "id": "b",
            "text": "t",
            "expected_agent": "spec_coder_agent",
            "expected_auth_name": "spec_coder",
            "also_acceptable": ["modify_pr_agent"],
            "tags": ["ambiguous"],
        },
        {
            "id": "c",
            "text": "t",
            "expected_agent": "none",
            "expected_auth_name": "none",
        },
        {
            "id": "d",
            "text": "t",
            "expected_agent": "api_agent",
            "expected_auth_name": "api_agent",
        },
    ]
    outcomes = {
        "a": {"routed_to": "web_quality_automation_engineer", "turn": 1},
        "b": {"routed_to": "modify_pr_agent", "turn": 2},
        "c": {"routed_to": None, "turn": None},
        "d": {"error": "TimeoutError"},
    }
    summary = routing.score(cases, outcomes)
    assert summary["totals"] == {"n": 3, "strict": 2, "lenient": 3, "auth": 3}
    assert [row["id"] for row in summary["confusion"]] == ["b"]
    assert summary["errors"] == [{"id": "d", "error": "TimeoutError"}]
    assert summary["per_tag"]["ambiguous"] == {"n": 1, "strict": 0, "lenient": 1}
    assert "strict  : 2/3" in routing.format_report(summary)


# ---------------------------------------------------------------- review


def test_review_dataset_is_valid_and_anchors_resolve():
    cases = review.load_cases()
    assert review.validate_cases(cases) == []
    required = [b for c in cases for b in c["bugs"] if not b.get("optional")]
    assert len(required) >= 10
    kinds = {b["kind"] for b in required}
    assert {"logic", "secret_leak", "injection", "over_broad_permission"} <= kinds
    assert any(not c["bugs"] for c in cases), "expected a clean control case"


def test_no_real_secret_is_committed():
    for case in review.load_cases():
        if "BILLING_API_KEY" in case["diff"]:
            assert review.SECRET_PLACEHOLDER in case["diff"]
    rendered = review.render_diff('KEY = "{{PLANTED_SECRET}}"')
    assert review.SECRET_PLACEHOLDER not in rendered
    assert "bk_live_" in rendered


def test_new_file_lines_tracks_post_image_numbers():
    diff = (
        "--- a/x.py\n+++ b/x.py\n@@ -1,3 +1,4 @@\n a\n-b\n+B\n+C\n c\n"
        "@@ -10,1 +11,2 @@\n z\n+added\n"
    )
    lines = review.new_file_lines(diff)["x.py"]
    assert lines[2] == ("B", True)
    assert lines[3] == ("C", True)
    assert lines[4] == ("c", False)
    assert lines[12] == ("added", True)


def test_locate_bug_rejects_ambiguous_anchor():
    files = {"x.py": {1: ("dup", True), 2: ("dup", True)}}
    with pytest.raises(ValueError):
        review.locate_bug({"id": "b", "file": "x.py", "anchor": "dup"}, files)


def test_parse_findings_takes_last_json_block():
    text = (
        '```json\n{"findings": [{"file": "old"}]}\n```\n'
        'Final:\n```json\n{"findings": [{"file": "a.py", "line": 3}]}\n```'
    )
    assert review.parse_findings(text) == [{"file": "a.py", "line": 3}]
    assert review.parse_findings("no json here") is None


def _bugs():
    return [
        {
            "id": "b1",
            "file": "app/x.py",
            "lines": [10, 10],
            "keywords": ["sql"],
            "kind": "injection",
        },
        {
            "id": "b2",
            "file": "app/x.py",
            "lines": [30, 32],
            "keywords": ["shell"],
            "kind": "injection",
        },
        {
            "id": "opt",
            "file": "app/x.py",
            "lines": [50, 50],
            "keywords": ["limit"],
            "optional": True,
            "kind": "robustness",
        },
    ]


def test_match_findings_by_line_keyword_duplicate_and_fp():
    findings = [
        {"file": "b/app/x.py", "line": 12, "title": "SQL injection"},  # b1 by line
        {"file": "app/x.py", "line": 11, "title": "also sql"},  # duplicate of b1
        {"file": "x.py", "line": 99, "title": "shell=True command"},  # b2 by keyword
        {"file": "app/x.py", "line": 50, "title": "unbounded limit"},  # optional
        {"file": "app/x.py", "line": 70, "title": "naming nit"},  # false positive
        {"file": "other.py", "line": 10, "title": "sql"},  # wrong file -> FP
    ]
    result = review.match_findings(_bugs(), findings)
    assert result["caught"] == {"b1": 0, "b2": 2}
    assert result["duplicates"] == [1]
    assert result["optional_hits"] == [3]
    assert result["false_positives"] == [4, 5]


def test_score_and_summarize_review_runs():
    case = {
        "id": "c1",
        "bugs": [
            {**_bugs()[0], "expected_by": ["code_reviewer", "security_reviewer"]},
            {**_bugs()[1], "kind": "logic", "expected_by": ["code_reviewer"]},
        ],
    }
    findings = {
        "findings": [
            {"file": "app/x.py", "line": 10, "severity": "high", "title": "sql"}
        ]
    }
    response = "Review\n```json\n" + json.dumps(findings) + "\n```"
    sec = review.score_run(case, "security_reviewer", response)
    control = review.score_run(
        {"id": "clean", "bugs": []},
        "security_reviewer",
        '```json\n{"findings": [{"file": "a.py", "line": 1, "severity": "critical"}]}\n```',
    )
    unparsed = review.score_run(case, "code_reviewer", "x.py has a shell problem")
    summary = review.summarize([sec, control, unparsed])
    s = summary["security_reviewer"]["totals"]
    assert (s["expected_caught"], s["expected_n"]) == (1, 1)
    assert (s["all_caught"], s["all_n"]) == (1, 2)
    assert (s["fp"], s["fp_high"], s["control_fp"]) == (1, 1, 1)
    c = summary["code_reviewer"]["totals"]
    assert c["parsed"] == 0 and c["expected_caught"] == 1  # keyword fallback
    assert "fp_scored_runs" not in c


# ---------------------------------------------------------------- skipping


def test_endpoint_requires_base_url_and_key(monkeypatch):
    for key in (
        "OPENAI_BASE_URL",
        "LITELLM_BASE_URL",
        "OPENAI_API_KEY",
        "LITELLM_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LITELLM_API_KEY", "k")
    assert not common.endpoint_configured()
    monkeypatch.setenv("LITELLM_BASE_URL", "http://proxy")
    assert common.endpoint_configured()


def test_skip_exits_zero_unless_required(capsys):
    with pytest.raises(SystemExit) as skipped:
        common.skip_or_fail("x", require=False)
    assert skipped.value.code == 0
    assert "SKIP x" in capsys.readouterr().out
    with pytest.raises(SystemExit) as required:
        common.skip_or_fail("x", require=True)
    assert required.value.code == 2
