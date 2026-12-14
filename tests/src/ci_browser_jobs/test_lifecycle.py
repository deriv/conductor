"""Guard: Builder pages follow ci_browser_jobs status, not the submit workflow."""

from __future__ import annotations

from unittest.mock import patch

from src.ci_browser_jobs.lifecycle import JOB_STATUS_TO_BUILDER, sync_builder


def test_job_status_maps_onto_builder_stages() -> None:
    assert JOB_STATUS_TO_BUILDER["pending"] == "dispatched"
    assert JOB_STATUS_TO_BUILDER["running"] == "in_progress"
    assert JOB_STATUS_TO_BUILDER["interrupted"] == "in_progress"
    assert JOB_STATUS_TO_BUILDER["completed"] == "completed"
    assert JOB_STATUS_TO_BUILDER["failed"] == "failed"
    assert JOB_STATUS_TO_BUILDER["cancelled"] == "cancelled"


def test_sync_builder_writes_agent_status_and_job_id() -> None:
    job = {
        "id": "11111111-1111-4111-8111-111111111111",
        "dashboard": {
            "kind": "spec_to_pr",
            "stage": "spec_to_pr",
            "repository": "your-org/demo",
            "source_issue_number": 7,
            "pipeline_run_id": "pipe-1",
            "created_by": "bot",
            "dispatch_inputs": {"repository": "your-org/demo"},
        },
    }
    with patch("src.ci_browser_jobs.lifecycle.record_from_env") as record:
        sync_builder(job, agent_status="running")

    record.assert_called_once()
    kwargs = record.call_args.kwargs
    assert kwargs["status"] == "in_progress"
    assert kwargs["stage"] == "spec_to_pr"
    assert kwargs["dispatch_inputs"]["ci_browser_job_id"] == job["id"]


def test_sync_builder_ignores_jobs_without_dashboard() -> None:
    with patch("src.ci_browser_jobs.lifecycle.record_from_env") as record:
        sync_builder({"id": "job-1"}, agent_status="completed")
    record.assert_not_called()


def test_sync_builder_quality_check_copies_dashboard_repository() -> None:
    """Explore jobs put repository on dashboard, not nested dispatch_inputs.

    Replacing builder_workflow_runs.dispatch_inputs without it hides the row
    from project quality-check history (filtered on dispatch_inputs.repository).
    """
    job = {
        "id": "11111111-1111-4111-8111-111111111111",
        "dashboard": {
            "kind": "quality_check",
            "stage": "quality_check",
            "repository": "your-org/your-website",
            "github_run_id": "42",
            "dispatch_inputs": {
                "mode": "explore",
                "url": "https://staging.your-org.com",
                "query": "walk the site",
            },
        },
    }
    with patch("src.ci_browser_jobs.lifecycle.record_quality_check_outcome") as record:
        sync_builder(job, agent_status="running")

    record.assert_called_once()
    inputs = record.call_args.kwargs["dispatch_inputs"]
    assert inputs["repository"] == "your-org/your-website"
    assert inputs["ci_browser_job_id"] == job["id"]
    assert record.call_args.kwargs["status"] == "in_progress"


def test_sync_builder_copies_pr_number_for_spec_to_pr() -> None:
    job = {
        "id": "11111111-1111-4111-8111-111111111111",
        "dashboard": {
            "kind": "review_fix",
            "stage": "spec_to_pr",
            "repository": "your-org/demo",
            "source_issue_number": 7,
            "pr_number": 34,
            "feature_path": "openspec/changes/login",
            "pipeline_run_id": "pipe-1",
        },
    }
    with patch("src.ci_browser_jobs.lifecycle.record_from_env") as record:
        sync_builder(job, agent_status="running")

    inputs = record.call_args.kwargs["dispatch_inputs"]
    assert inputs["repository"] == "your-org/demo"
    assert inputs["pr_number"] == "34"
    assert inputs["feature_path"] == "openspec/changes/login"
    assert inputs["issue_number"] == "7"
    assert inputs["ci_browser_job_id"] == job["id"]


def test_sync_builder_verifier_also_updates_quality_check_row() -> None:
    job = {
        "id": "11111111-1111-4111-8111-111111111111",
        "dashboard": {
            "kind": "verifier",
            "stage": "verifier",
            "mode": "verify",
            "repository": "your-org/demo",
            "source_issue_number": 7,
            "pipeline_run_id": "pipe-1",
            "dispatch_inputs": {
                "mode": "verify",
                "url": "https://preview.your-app.com",
            },
        },
    }
    with (
        patch("src.ci_browser_jobs.lifecycle.record_from_env") as record_stage,
        patch(
            "src.ci_browser_jobs.lifecycle.record_quality_check_outcome"
        ) as record_qc,
    ):
        sync_builder(job, agent_status="running")

    record_stage.assert_called_once()
    assert record_stage.call_args.kwargs["stage"] == "verifier"
    assert record_stage.call_args.kwargs["status"] == "in_progress"
    record_qc.assert_called_once()
    assert record_qc.call_args.kwargs["status"] == "in_progress"
    assert record_qc.call_args.kwargs["dispatch_inputs"]["mode"] == "verify"


def test_sync_builder_verifier_without_issue_still_updates_quality_check() -> None:
    job = {
        "id": "11111111-1111-4111-8111-111111111111",
        "dashboard": {
            "kind": "verifier",
            "stage": "verifier",
            "repository": "your-org/demo",
            "dispatch_inputs": {"mode": "verify"},
        },
    }
    with (
        patch("src.ci_browser_jobs.lifecycle.record_from_env") as record_stage,
        patch(
            "src.ci_browser_jobs.lifecycle.record_quality_check_outcome"
        ) as record_qc,
    ):
        sync_builder(job, agent_status="running")

    record_stage.assert_not_called()
    record_qc.assert_called_once()


def test_sync_builder_ignores_verifier_fix_even_with_verifier_stage() -> None:
    job = {
        "id": "11111111-1111-4111-8111-111111111111",
        "dashboard": {
            "kind": "verifier_fix",
            "stage": "verifier",
            "repository": "your-org/demo",
            "source_issue_number": 7,
            "pipeline_run_id": "pipe-1",
        },
    }
    with patch("src.ci_browser_jobs.lifecycle.record_from_env") as record:
        sync_builder(job, agent_status="running")
        sync_builder(job, agent_status="completed")
    record.assert_not_called()


def test_job_is_superseded_when_spec_pr_exists() -> None:
    from src.ci_browser_jobs.lifecycle import job_is_superseded

    job = {
        "id": "job-1",
        "dashboard": {
            "stage": "issue_to_spec",
            "repository": "your-org/demo",
            "source_issue_number": 7,
        },
    }
    with patch(
        "src.ci_browser_jobs.lifecycle.stage_deliverable_exists",
        return_value=True,
    ):
        assert job_is_superseded(job) is True


def test_job_is_superseded_skips_later_stages() -> None:
    from src.ci_browser_jobs.lifecycle import job_is_superseded

    job = {
        "id": "job-1",
        "dashboard": {
            "stage": "code_review",
            "repository": "your-org/demo",
            "source_issue_number": 7,
        },
    }
    with patch("src.ci_browser_jobs.lifecycle.stage_deliverable_exists") as exists:
        assert job_is_superseded(job) is False
        exists.assert_not_called()
