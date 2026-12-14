from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from scripts.spec_to_pr import review_fix_loop as loop

REPOSITORY = "your-org/demo"
PR_NUMBER = 12
FEATURE_PATH = "openspec/changes/add-review-loop"
PIPELINE_ID = "11111111-1111-4111-8111-111111111111"
SHA_1 = "a" * 40
SHA_2 = "b" * 40

CODE_FINDING = """\
## PR Review - Issues Found

### 🟡 MEDIUM Priority (Consider)
1. **[src/app.py:10]** Missing regression test.
   - **Fix**: Add a focused test.
"""

CODE_CLEAN = """\
## PR Review - No Issues Found

**Quality Score**: 10/10
**Merge Recommendation**: ✅ READY TO MERGE
"""

SECURITY_CLEAN = """\
## 🔒 Security Review — your-org/demo#12

**Verdict:** ✅ APPROVED — No critical or high security issues found.
"""


def _review(
    review_id: int,
    body: str,
    *,
    source: str,
    cycle: int = 1,
    head: str = SHA_1,
) -> dict[str, object]:
    marker = (
        f"<!-- conductor-review source={source} correlation={PIPELINE_ID} "
        f"cycle={cycle} head={head} -->"
    )
    return {"id": review_id, "body": f"{body}\n\n{marker}"}


def _review_pair(
    first_id: int,
    code_body: str,
    security_body: str,
    *,
    cycle: int = 1,
    head: str = SHA_1,
) -> list[dict[str, object]]:
    return [
        _review(
            first_id,
            code_body,
            source="code_review",
            cycle=cycle,
            head=head,
        ),
        _review(
            first_id + 1,
            security_body,
            source="security_review",
            cycle=cycle,
            head=head,
        ),
    ]


def _runs(cycle: int) -> dict[str, loop.ReviewWorkflowRun]:
    return {
        "code_review": loop.ReviewWorkflowRun(
            stage="code_review",
            workflow_id="ai-code-pr-review-dispatch.yml",
            run_id=cycle * 10 + 1,
            run_url=f"https://github.com/your-org/conductor/actions/runs/{cycle}1",
        ),
        "security_review": loop.ReviewWorkflowRun(
            stage="security_review",
            workflow_id="ai-security-pr-review-dispatch.yml",
            run_id=cycle * 10 + 2,
            run_url=f"https://github.com/your-org/conductor/actions/runs/{cycle}2",
        ),
    }


def _patch_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    *,
    reviews: list[list[dict[str, object]]],
) -> tuple[MagicMock, MagicMock, MagicMock, MagicMock]:
    monkeypatch.setenv("CI_BROWSER_WAIT", "true")
    dispatch = MagicMock(side_effect=lambda **kwargs: _runs(kwargs["cycle"]))
    fixer = MagicMock(return_value="fixed")
    record = MagicMock()
    draft = MagicMock()
    monkeypatch.setattr(loop, "_dispatch_review_workflows", dispatch)
    monkeypatch.setattr(
        loop,
        "_wait_for_review_workflows",
        MagicMock(side_effect=lambda runs, **_kwargs: runs),
    )
    monkeypatch.setattr(
        loop, "_list_pull_request_reviews", MagicMock(side_effect=reviews)
    )
    monkeypatch.setattr(loop, "_run_spec_coder_fix", fixer)
    monkeypatch.setattr(loop, "_record_review_stage", record)
    monkeypatch.setattr(loop, "_set_feature_pr_draft", draft)
    monkeypatch.setattr(
        loop, "_fetch_pull_request_head_sha", MagicMock(return_value=SHA_1)
    )
    return dispatch, fixer, record, draft


def test_clean_reviews_finish_without_fix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch, fixer, record, draft = _patch_dependencies(
        monkeypatch,
        reviews=[
            [],
            _review_pair(1, CODE_CLEAN, SECURITY_CLEAN),
        ],
    )

    result = loop.run_review_fix_loop(
        repository=REPOSITORY,
        pr_number=PR_NUMBER,
        feature_path=FEATURE_PATH,
        actor="octocat",
        pipeline_run_id=PIPELINE_ID,
        source_issue_number=7,
        max_cycles=3,
        hub_token="hub-token",
        target_token="target-token",
    )

    assert result.cycles_run == 1
    assert result.fixes_run == 0
    assert dispatch.call_count == 1
    fixer.assert_not_called()
    assert [call.kwargs["draft"] for call in draft.call_args_list] == [False]
    assert [
        (call.kwargs["stage"], call.kwargs["status"], call.kwargs["cycle"])
        for call in record.call_args_list
    ] == [
        ("code_review", "in_progress", 1),
        ("security_review", "in_progress", 1),
        ("code_review", "completed", 1),
        ("security_review", "completed", 1),
    ]


def test_findings_are_fixed_then_reviews_repeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch, fixer, record, draft = _patch_dependencies(
        monkeypatch,
        reviews=[
            [],
            _review_pair(1, CODE_FINDING, SECURITY_CLEAN),
            _review_pair(1, CODE_FINDING, SECURITY_CLEAN),
            [
                *_review_pair(1, CODE_FINDING, SECURITY_CLEAN),
                *_review_pair(
                    3,
                    CODE_CLEAN,
                    SECURITY_CLEAN,
                    cycle=2,
                    head=SHA_2,
                ),
            ],
        ],
    )
    monkeypatch.setattr(
        loop,
        "_fetch_pull_request_head_sha",
        MagicMock(side_effect=[SHA_1, SHA_1, SHA_2, SHA_2, SHA_2]),
    )

    result = loop.run_review_fix_loop(
        repository=REPOSITORY,
        pr_number=PR_NUMBER,
        feature_path=FEATURE_PATH,
        actor="octocat",
        pipeline_run_id=PIPELINE_ID,
        source_issue_number=7,
        max_cycles=3,
        hub_token="hub-token",
        target_token="target-token",
    )

    assert result.cycles_run == 2
    assert result.fixes_run == 1
    assert dispatch.call_count == 2
    fixer.assert_called_once()
    assert [call.kwargs["draft"] for call in draft.call_args_list] == [False]
    assert "Missing regression test" in fixer.call_args.kwargs["findings_text"]
    assert any(
        call.kwargs["stage"] == "code_review"
        and call.kwargs["status"] == "in_progress"
        and call.kwargs.get("findings_count") == 1
        for call in record.call_args_list
    )


def test_cycle_limit_fails_with_remaining_findings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_dependencies(
        monkeypatch,
        reviews=[
            [],
            _review_pair(1, CODE_FINDING, SECURITY_CLEAN),
        ],
    )

    with pytest.raises(loop.ReviewLoopError, match="after 1 cycle"):
        loop.run_review_fix_loop(
            repository=REPOSITORY,
            pr_number=PR_NUMBER,
            feature_path=FEATURE_PATH,
            actor="octocat",
            pipeline_run_id=PIPELINE_ID,
            source_issue_number=7,
            max_cycles=1,
            hub_token="hub-token",
            target_token="target-token",
        )


def test_missing_structured_review_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_dependencies(
        monkeypatch,
        reviews=[
            [],
            _review_pair(1, "looks good", SECURITY_CLEAN),
        ],
    )

    with pytest.raises(loop.ReviewLoopError, match="code review result"):
        loop.run_review_fix_loop(
            repository=REPOSITORY,
            pr_number=PR_NUMBER,
            feature_path=FEATURE_PATH,
            actor="octocat",
            pipeline_run_id=PIPELINE_ID,
            source_issue_number=7,
            max_cycles=2,
            hub_token="hub-token",
            target_token="target-token",
        )


def test_head_change_during_review_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_dependencies(
        monkeypatch,
        reviews=[[], _review_pair(1, CODE_CLEAN, SECURITY_CLEAN)],
    )
    monkeypatch.setattr(
        loop,
        "_fetch_pull_request_head_sha",
        MagicMock(side_effect=[SHA_1, SHA_2]),
    )

    with pytest.raises(loop.ReviewLoopError, match="head changed"):
        loop.run_review_fix_loop(
            repository=REPOSITORY,
            pr_number=PR_NUMBER,
            feature_path=FEATURE_PATH,
            actor="octocat",
            pipeline_run_id=PIPELINE_ID,
            source_issue_number=7,
            max_cycles=2,
            hub_token="hub-token",
            target_token="target-token",
        )


def test_resolve_actor_accepts_github_and_dashboard_identities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GITHUB_ACTOR", raising=False)

    monkeypatch.setenv("REVIEW_ACTOR", "conductor-automation[bot]")
    assert loop._resolve_actor() == "conductor-automation[bot]"

    monkeypatch.setenv("REVIEW_ACTOR", "dev@example.com")
    assert loop._resolve_actor() == "dev@example.com"

    monkeypatch.setenv("REVIEW_ACTOR", "octocat")
    assert loop._resolve_actor() == "octocat"

    monkeypatch.delenv("REVIEW_ACTOR", raising=False)
    monkeypatch.setenv("GITHUB_ACTOR", "github-actions[bot]")
    assert loop._resolve_actor() == "github-actions[bot]"

    monkeypatch.delenv("GITHUB_ACTOR", raising=False)
    monkeypatch.setenv("REVIEW_ACTOR", "   ")
    assert loop._resolve_actor() == "ci"


def test_resolve_actor_rejects_invalid_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GITHUB_ACTOR", raising=False)

    monkeypatch.setenv("REVIEW_ACTOR", "Sample User")
    with pytest.raises(loop.ReviewLoopError, match="invalid format"):
        loop._resolve_actor()

    monkeypatch.setenv("REVIEW_ACTOR", "a" * 255)
    with pytest.raises(loop.ReviewLoopError, match="invalid format"):
        loop._resolve_actor()


def test_github_actions_dispatches_reviews_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch, fixer, record, draft = _patch_dependencies(
        monkeypatch,
        reviews=[[]],
    )
    monkeypatch.setattr(loop, "should_wait", lambda: False)
    wait = MagicMock(side_effect=AssertionError("must not wait on GHA"))
    monkeypatch.setattr(loop, "_wait_for_review_workflows", wait)

    result = loop.run_review_fix_loop(
        repository=REPOSITORY,
        pr_number=PR_NUMBER,
        feature_path=FEATURE_PATH,
        actor="octocat",
        pipeline_run_id=PIPELINE_ID,
        source_issue_number=7,
        max_cycles=3,
        hub_token="hub-token",
        target_token="target-token",
    )

    assert result.cycles_run == 1
    assert result.fixes_run == 0
    assert dispatch.call_count == 1
    wait.assert_not_called()
    fixer.assert_not_called()
    draft.assert_not_called()
    assert [
        (call.kwargs["stage"], call.kwargs["status"], call.kwargs["cycle"])
        for call in record.call_args_list
    ] == [
        ("code_review", "in_progress", 1),
        ("security_review", "in_progress", 1),
    ]


def test_resume_after_reviews_enqueues_spec_coder_fix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = MagicMock()
    store.list_by_review_cycle.return_value = [
        {
            "id": "code",
            "status": "completed",
            "dashboard": {"kind": "code_review"},
        },
        {
            "id": "sec",
            "status": "completed",
            "dashboard": {"kind": "security_review"},
        },
    ]
    monkeypatch.setattr("src.ci_browser_jobs.store.CiBrowserJobStore", lambda: store)
    monkeypatch.setattr(
        loop,
        "_list_pull_request_reviews",
        MagicMock(return_value=_review_pair(1, CODE_FINDING, SECURITY_CLEAN)),
    )
    monkeypatch.setattr(
        loop.github_app_auth, "resolve_token", MagicMock(return_value="tok")
    )
    fixer = MagicMock(side_effect=loop._ReviewFixQueued("fix-job"))
    monkeypatch.setattr(loop, "_run_spec_coder_fix", fixer)

    dash = {
        "autofix_mode": True,
        "correlation_id": PIPELINE_ID,
        "cycle": "1",
        "repository": REPOSITORY,
        "pr_number": PR_NUMBER,
        "feature_path": FEATURE_PATH,
        "created_by": "octocat",
        "pipeline_run_id": PIPELINE_ID,
        "source_issue_number": 7,
        "max_cycles": 3,
        "expected_head_sha": SHA_1,
    }
    assert loop.resume_after_reviews(dash) is False
    fixer.assert_called_once()
    assert fixer.call_args.kwargs["wait"] is False


def test_resume_after_reviews_clean_returns_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = MagicMock()
    store.list_by_review_cycle.return_value = [
        {
            "id": "code",
            "status": "completed",
            "dashboard": {"kind": "code_review"},
        },
        {
            "id": "sec",
            "status": "completed",
            "dashboard": {"kind": "security_review"},
        },
    ]
    monkeypatch.setattr("src.ci_browser_jobs.store.CiBrowserJobStore", lambda: store)
    monkeypatch.setattr(
        loop,
        "_list_pull_request_reviews",
        MagicMock(return_value=_review_pair(1, CODE_CLEAN, SECURITY_CLEAN)),
    )
    monkeypatch.setattr(
        loop.github_app_auth, "resolve_token", MagicMock(return_value="tok")
    )
    draft = MagicMock()
    monkeypatch.setattr(loop, "_set_feature_pr_draft", draft)
    fixer = MagicMock()
    monkeypatch.setattr(loop, "_run_spec_coder_fix", fixer)

    dash = {
        "autofix_mode": True,
        "correlation_id": PIPELINE_ID,
        "cycle": "1",
        "repository": REPOSITORY,
        "pr_number": PR_NUMBER,
        "feature_path": FEATURE_PATH,
        "expected_head_sha": SHA_1,
    }
    assert loop.resume_after_reviews(dash) is True
    fixer.assert_not_called()
    assert draft.call_args.kwargs["draft"] is False
