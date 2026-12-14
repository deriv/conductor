"""Tests for parsing review findings and filing/dispatching them to issue-to-spec."""

from __future__ import annotations

import textwrap
from unittest.mock import MagicMock, patch

from src.tools import review_finding_issues as filer

CODE_REVIEW_BODY = textwrap.dedent(
    """
    ## PR Review - Issues Found

    **Quality Score**: 3/10 | **Merge Recommendation**: 🚫 DO NOT MERGE

    ### Summary
    Found critical issues.

    ### 🚫 CRITICAL (Must Fix)
    1. **[src/app.ts:184]** SQL injection via string concatenation.
       - **Impact**: Attacker can read arbitrary DB rows.
       - **Fix**: Use parameterized queries.

    ### 🔴 HIGH Priority (Should Fix)
    1. **[src/utils.ts:42]** Missing null check causes crash.
       - **Impact**: Crashes on empty input.
       - **Fix**: Add null guard.

    ### 🟡 MEDIUM Priority (Consider)
    1. **[src/foo.ts:10]** Minor style issue.
       - **Fix**: Rename variable.

    ### 🟢 LOW Priority (Optional)
    1. **[README.md:1]** Typo.

    ### Suggested Cursor Prompts
    - `Fix the SQL injection in src/app.ts.`
    """
).strip()

CODE_REVIEW_CLEAN_BODY = textwrap.dedent(
    """
    ## PR Review - No Issues Found

    **Quality Score**: 10/10
    **Merge Recommendation**: ✅ READY TO MERGE

    No issues found. Checked for bugs and code quality.
    """
).strip()

SECURITY_REVIEW_BODY = textwrap.dedent(
    """
    ## 🔒 Security Review — org/repo#12

    **Verdict:** ⚠️ CHANGES REQUESTED

    **Security Score:** 40 / 100
    **Domains Reviewed:** Backend
    **Scanner Tools Run:** semgrep

    ---

    ### 🚫 CRITICAL Issues (1)

    #### Hardcoded secret in config
    - **Location:** `config/settings.py:12`
    - **Finding:** API key committed to source.
    - **Attack scenario:** Anyone with repo access can use the key.
    - **Fix:** Move to env var / secret manager.

    ---

    ### 🔴 HIGH Issues (1)

    #### Missing auth on admin endpoint
    - **Location:** `routes/admin.py:30`
    - **Finding:** No auth decorator.
    - **Fix:** Add auth_required.

    ### 🟡 MEDIUM Issues (0)

    ### ℹ️ LOW / Informational (0)
    """
).strip()


def test_parse_code_review_findings_extracts_critical_and_high_only() -> None:
    findings = filer.parse_code_review_findings(CODE_REVIEW_BODY)

    assert [f.severity for f in findings] == ["CRITICAL", "HIGH"]
    assert findings[0].location == "src/app.ts:184"
    assert findings[0].title.startswith("SQL injection")
    assert findings[1].location == "src/utils.ts:42"
    assert findings[1].title.startswith("Missing null check")


def test_parse_code_review_findings_empty_for_clean_review() -> None:
    assert filer.parse_code_review_findings(CODE_REVIEW_CLEAN_BODY) == []


def test_parse_code_review_findings_can_include_medium_for_autofix() -> None:
    findings = filer.parse_code_review_findings(
        CODE_REVIEW_BODY,
        severities=frozenset({"CRITICAL", "HIGH", "MEDIUM"}),
    )
    assert [finding.severity for finding in findings] == [
        "CRITICAL",
        "HIGH",
        "MEDIUM",
    ]


def test_parse_security_review_findings_extracts_critical_and_high_only() -> None:
    findings = filer.parse_security_review_findings(SECURITY_REVIEW_BODY)

    assert [f.severity for f in findings] == ["CRITICAL", "HIGH"]
    assert findings[0].title == "Hardcoded secret in config"
    assert findings[0].location == "config/settings.py:12"
    assert findings[1].title == "Missing auth on admin endpoint"
    assert findings[1].location == "routes/admin.py:30"


def test_finding_fingerprint_is_stable_and_input_sensitive() -> None:
    finding = filer.Finding(
        severity="CRITICAL", title="SQL injection", location="src/app.ts:184", detail=""
    )
    other = filer.Finding(
        severity="CRITICAL", title="SQL injection", location="src/app.ts:185", detail=""
    )

    fp1 = filer.finding_fingerprint("org/repo", "code-review", finding)
    fp2 = filer.finding_fingerprint("org/repo", "code-review", finding)
    fp3 = filer.finding_fingerprint("org/repo", "code-review", other)

    assert fp1 == fp2
    assert fp1 != fp3


def _mock_response(
    status_code: int, json_body: dict | None = None, text: str = ""
) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.text = text
    response.json.return_value = json_body or {}
    return response


def _mock_client(get_response: MagicMock, post_responses: list[MagicMock]) -> MagicMock:
    client = MagicMock()
    client.get.return_value = get_response
    client.post.side_effect = post_responses
    client.__enter__.return_value = client
    client.__exit__.return_value = None
    return client


def test_file_and_dispatch_findings_creates_issue_and_dispatches() -> None:
    finding = filer.Finding(
        severity="CRITICAL",
        title="SQL injection",
        location="src/app.ts:184",
        detail="detail",
    )
    search_response = _mock_response(200, {"total_count": 0})
    create_response = _mock_response(
        201, {"number": 42, "html_url": "https://github.com/org/repo/issues/42"}
    )
    dispatch_response = _mock_response(204)
    client = _mock_client(search_response, [create_response, dispatch_response])

    with (
        patch("src.tools.review_finding_issues.httpx.Client", return_value=client),
        patch.object(filer.github_app_auth, "resolve_token", return_value="hub-token"),
    ):
        filed = filer.file_and_dispatch_findings(
            "pr-token", "org/repo", 7, "code-review", [finding]
        )

    assert len(filed) == 1
    assert filed[0]["number"] == 42

    create_call = client.post.call_args_list[0]
    assert create_call.args[0] == "https://api.github.com/repos/org/repo/issues"
    assert create_call.kwargs["json"]["labels"] == [
        "automated-finding",
        "source:code-review",
    ]

    dispatch_call = client.post.call_args_list[1]
    assert (
        dispatch_call.args[0]
        == "https://api.github.com/repos/your-org/conductor/actions/workflows/"
        "ai-issue-to-spec-dispatch.yml/dispatches"
    )
    assert dispatch_call.kwargs["json"]["inputs"]["repository"] == "org/repo"
    assert dispatch_call.kwargs["json"]["inputs"]["issue_number"] == "42"
    assert dispatch_call.kwargs["json"]["inputs"]["skip_if_pr_exists"] == "true"


def test_file_and_dispatch_findings_skips_duplicate_open_issue() -> None:
    finding = filer.Finding(
        severity="HIGH",
        title="Missing null check",
        location="src/utils.ts:42",
        detail="detail",
    )
    search_response = _mock_response(200, {"total_count": 1})
    client = _mock_client(search_response, [])

    with patch("src.tools.review_finding_issues.httpx.Client", return_value=client):
        filed = filer.file_and_dispatch_findings(
            "pr-token", "org/repo", 7, "code-review", [finding]
        )

    assert filed == []
    client.post.assert_not_called()


def test_file_and_dispatch_findings_skips_dispatch_without_hub_token() -> None:
    finding = filer.Finding(
        severity="CRITICAL",
        title="SQL injection",
        location="src/app.ts:184",
        detail="detail",
    )
    search_response = _mock_response(200, {"total_count": 0})
    create_response = _mock_response(
        201, {"number": 5, "html_url": "https://github.com/org/repo/issues/5"}
    )
    client = _mock_client(search_response, [create_response])

    with (
        patch("src.tools.review_finding_issues.httpx.Client", return_value=client),
        patch.object(filer.github_app_auth, "resolve_token", return_value=None),
    ):
        filed = filer.file_and_dispatch_findings(
            "pr-token", "org/repo", 7, "code-review", [finding]
        )

    assert len(filed) == 1
    assert client.post.call_count == 1
