"""Tests for the hub review-run stage recorder."""

from __future__ import annotations

from typing import Any

import pytest

from scripts.workflow_runs import review_stage


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "PIPELINE_RUN_ID",
        "SOURCE_ISSUE_NUMBER",
        "CODE_REVIEW_CYCLE",
        "SECURITY_REVIEW_CYCLE",
    ):
        monkeypatch.delenv(name, raising=False)


def _capture(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        review_stage,
        "record_from_env",
        lambda **kwargs: calls.append(kwargs) or True,
    )
    return calls


@pytest.mark.parametrize(
    ("stage", "cycle_env"),
    [
        ("code_review", "CODE_REVIEW_CYCLE"),
        ("security_review", "SECURITY_REVIEW_CYCLE"),
    ],
)
def test_records_terminal_status_against_the_dispatched_attempt(
    monkeypatch: pytest.MonkeyPatch, stage: str, cycle_env: str
) -> None:
    calls = _capture(monkeypatch)
    monkeypatch.setenv("PIPELINE_RUN_ID", "11111111-1111-4111-8111-111111111111")
    monkeypatch.setenv("SOURCE_ISSUE_NUMBER", "7")
    monkeypatch.setenv(cycle_env, "3")

    review_stage.record_review_stage(
        stage=stage,
        status="completed",
        repository="your-org/demo",
        pr_number=42,
        findings_count=2,
    )

    assert len(calls) == 1
    call = calls[0]
    assert call["stage"] == stage
    assert call["status"] == "completed"
    assert call["source_issue_number"] == 7
    assert call["pipeline_run_id"] == "11111111-1111-4111-8111-111111111111"
    # Must match the attempt the dashboard inserted, or the terminal status
    # lands on a second row and the card sits on in_progress until it ages out.
    assert call["attempt"] == 3
    assert call["finished_at"]
    assert call["dispatch_inputs"] == {
        "repository": "your-org/demo",
        "pr_number": "42",
        "review_cycle": "3",
        "findings_count": "2",
    }
    assert call["implementation_pr_url"] == "https://github.com/your-org/demo/pull/42"


def test_records_queued_job_id_on_dispatch_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _capture(monkeypatch)
    monkeypatch.setenv("PIPELINE_RUN_ID", "11111111-1111-4111-8111-111111111111")
    monkeypatch.setenv("SOURCE_ISSUE_NUMBER", "7")
    job_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

    review_stage.record_review_stage(
        stage="code_review",
        status="dispatched",
        repository="your-org/demo",
        pr_number=42,
        ci_browser_job_id=job_id,
    )

    assert calls[0]["status"] == "dispatched"
    assert calls[0]["dispatch_inputs"]["ci_browser_job_id"] == job_id
    assert calls[0].get("finished_at") is None


def test_skips_pr_event_reviews_that_have_no_pipeline_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _capture(monkeypatch)

    review_stage.record_review_stage(
        stage="code_review",
        status="completed",
        repository="your-org/demo",
        pr_number=42,
    )

    # Recording here would make build_lifecycle_event mint a pipeline_run_id
    # that no builder_pipeline_runs row owns, violating the FK.
    assert calls == []


@pytest.mark.parametrize("issue", ["", "not-a-number"])
def test_skips_when_the_issue_number_is_unusable(
    monkeypatch: pytest.MonkeyPatch, issue: str
) -> None:
    calls = _capture(monkeypatch)
    monkeypatch.setenv("PIPELINE_RUN_ID", "11111111-1111-4111-8111-111111111111")
    monkeypatch.setenv("SOURCE_ISSUE_NUMBER", issue)

    review_stage.record_review_stage(
        stage="code_review",
        status="failed",
        repository="your-org/demo",
        pr_number=42,
        error_summary="boom",
    )

    assert calls == []


def test_falls_back_to_attempt_one_when_the_cycle_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _capture(monkeypatch)
    monkeypatch.setenv("PIPELINE_RUN_ID", "11111111-1111-4111-8111-111111111111")
    monkeypatch.setenv("SOURCE_ISSUE_NUMBER", "7")

    review_stage.record_review_stage(
        stage="code_review",
        status="failed",
        repository="your-org/demo",
        pr_number=42,
        error_summary="boom",
    )

    assert calls[0]["attempt"] == 1
    assert calls[0]["error_summary"] == "boom"


def test_rejects_a_non_review_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    _capture(monkeypatch)
    with pytest.raises(ValueError, match="not a review stage"):
        review_stage.record_review_stage(
            stage="verifier",
            status="completed",
            repository="your-org/demo",
            pr_number=42,
        )
