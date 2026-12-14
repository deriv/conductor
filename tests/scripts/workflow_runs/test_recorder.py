"""Tests for the builder workflow run recorder."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.workflow_runs.__main__ import main as record_cli
from scripts.workflow_runs.recorder import (
    _postgrest_error_detail,
    _with_github_defaults,
    build_lifecycle_event,
    cancel_active_stages,
    cancel_superseded_stage_jobs,
    claim_interactive_builder_stage,
    derive_overall_status,
    lookup_pipeline_by_spec_pr,
    lookup_pipeline_run_id,
    previous_stages,
    record_interactive_stage,
    record_lifecycle_event,
    record_quality_check_outcome,
    redact_error_summary,
    resolve_actor,
    sanitize_dispatch_inputs,
    stage_deliverable_exists,
    upsert_lifecycle_event,
)


def test_redact_error_summary_strips_tokens_and_bounds_length() -> None:
    text = "boom token=abc123 " + ("x" * 600)
    cleaned = redact_error_summary(text)
    assert cleaned is not None
    assert "abc123" not in cleaned
    assert "[redacted]" in cleaned
    assert len(cleaned) <= 500


def test_sanitize_dispatch_inputs_drops_secrets() -> None:
    cleaned = sanitize_dispatch_inputs(
        {
            "repository": "your-org/demo",
            "issue_number": 12,
            "protection_bypass": "nope",
            "GITHUB_TOKEN": "secret",
            "Bad Key": "x",
        }
    )
    assert cleaned == {"repository": "your-org/demo", "issue_number": "12"}


def test_resolve_actor_prefers_dispatch_actor_over_the_dispatching_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_ACTOR", "conductor-github-app[bot]")
    monkeypatch.delenv("REVIEW_ACTOR", raising=False)
    monkeypatch.setenv("DISPATCH_ACTOR", "dev@example.com")
    assert resolve_actor() == "dev@example.com"

    monkeypatch.delenv("DISPATCH_ACTOR")
    assert resolve_actor() == "conductor-github-app[bot]"

    monkeypatch.delenv("GITHUB_ACTOR")
    assert resolve_actor() == "github-actions"
    assert resolve_actor("ci") == "ci"


def test_derive_overall_status() -> None:
    assert derive_overall_status({}) == "queued"
    assert derive_overall_status({"issue_to_spec": "in_progress"}) == "in_progress"
    assert derive_overall_status({"issue_to_spec": "failed"}) == "failed"
    assert derive_overall_status({"issue_to_spec": "skipped"}) == "skipped"
    assert derive_overall_status({"issue_to_spec": "completed"}) == "completed"
    assert derive_overall_status({"issue_to_spec": "dispatched"}) == "in_progress"
    assert (
        derive_overall_status(
            {
                "issue_to_spec": "completed",
                "spec_to_pr": "skipped",
            }
        )
        == "skipped"
    )
    assert (
        derive_overall_status(
            {
                "issue_to_spec": "completed",
                "spec_to_pr": "waiting_for_merge",
            }
        )
        == "waiting_for_merge"
    )
    assert (
        derive_overall_status(
            {
                "issue_to_spec": "failed",
                "spec_to_pr": "in_progress",
            }
        )
        == "in_progress"
    )
    assert (
        derive_overall_status(
            {
                "issue_to_spec": "completed",
                "spec_to_pr": "completed",
                "code_review": "in_progress",
                "security_review": "failed",
            }
        )
        == "failed"
    )
    assert (
        derive_overall_status(
            {
                "issue_to_spec": "completed",
                "spec_to_pr": "failed",
                "verifier": "completed",
            }
        )
        == "completed"
    )
    assert (
        derive_overall_status(
            {
                "issue_to_spec": "completed",
                "spec_to_pr": "completed",
                "code_review": "in_progress",
                "security_review": "completed",
                "verifier": "completed",
            }
        )
        == "completed"
    )
    assert (
        derive_overall_status(
            {
                "issue_to_spec": "completed",
                "spec_to_pr": "completed",
                "verifier": "completed",
                "quality_check": "skipped",
            }
        )
        == "skipped"
    )


def test_build_lifecycle_event_validates_stage_and_repo() -> None:
    event = build_lifecycle_event(
        stage="issue_to_spec",
        status="in_progress",
        repository="your-org/demo",
        source_issue_number=7,
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        artifact_urls=[
            "https://github.com/your-org/demo/pull/1",
            "http://evil.example",
        ],
        error_summary="failed ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345",
    )
    assert event.stage == "issue_to_spec"
    assert event.artifact_urls == ["https://github.com/your-org/demo/pull/1"]
    assert event.error_summary is not None
    assert "ghp_" not in event.error_summary


def test_build_lifecycle_event_accepts_review_stages() -> None:
    for stage in ("code_review", "security_review"):
        event = build_lifecycle_event(
            stage=stage,
            status="in_progress",
            repository="your-org/demo",
            source_issue_number=7,
        )
        assert event.stage == stage


def test_builder_review_stage_migration_updates_constraint() -> None:
    migrations = list(
        Path("supabase/migrations").glob("*_add_builder_review_stages.sql")
    )
    assert len(migrations) == 1
    sql = migrations[0].read_text(encoding="utf-8")
    assert "'code_review'" in sql
    assert "'security_review'" in sql
    assert "builder_workflow_runs_stage_check" in sql


def test_record_cli_records_the_dispatched_verifier(monkeypatch) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "scripts.workflow_runs.__main__.record_from_env",
        lambda **kwargs: calls.append(kwargs) is None,
    )
    monkeypatch.setenv("PIPELINE_RUN_ID", "11111111-1111-4111-8111-111111111111")

    exit_code = record_cli(
        [
            "--stage",
            "verifier",
            "--status",
            "dispatched",
            "--workflow-id",
            "verifier.yml",
            "--github-run-url",
            "https://github.com/your-org/your-repo/actions/runs/9",
        ]
    )

    assert exit_code == 0
    assert calls == [
        {
            "stage": "verifier",
            "status": "dispatched",
            "workflow_id": "verifier.yml",
            "github_run_url": ("https://github.com/your-org/your-repo/actions/runs/9"),
        }
    ]


def test_record_cli_comments_when_the_stage_starts(monkeypatch) -> None:
    posted: list[tuple] = []
    monkeypatch.setattr(
        "scripts.workflow_runs.__main__.record_from_env",
        lambda **_kwargs: True,
    )
    monkeypatch.setattr(
        "scripts.issue_to_pr.running_notice.post_running_comment",
        lambda *args, **kwargs: posted.append((args, kwargs)),
    )
    monkeypatch.setenv("PIPELINE_RUN_ID", "11111111-1111-4111-8111-111111111111")
    monkeypatch.setenv("GH_TOKEN", "tok")
    monkeypatch.setenv("TARGET_REPOSITORY", "your-org/demo")
    monkeypatch.setenv("SOURCE_ISSUE_NUMBER", "7")

    exit_code = record_cli(
        [
            "--stage",
            "verifier",
            "--status",
            "dispatched",
            "--github-run-url",
            "https://github.com/your-org/your-repo/actions/runs/9",
            "--comment-running",
        ]
    )

    assert exit_code == 0
    assert posted == [
        (
            ("tok", "your-org/demo", 7, "verifier"),
            {"run_url": ("https://github.com/your-org/your-repo/actions/runs/9")},
        )
    ]


def test_record_cli_still_comments_without_a_pipeline_run_id(monkeypatch) -> None:
    posted: list[tuple] = []
    called = False

    def _fail(**_kwargs: object) -> bool:
        nonlocal called
        called = True
        return True

    monkeypatch.setattr("scripts.workflow_runs.__main__.record_from_env", _fail)
    monkeypatch.setattr(
        "scripts.issue_to_pr.running_notice.post_running_comment",
        lambda *args, **kwargs: posted.append((args, kwargs)),
    )
    monkeypatch.setenv("PIPELINE_RUN_ID", "   ")
    monkeypatch.setenv("GH_TOKEN", "tok")
    monkeypatch.setenv("TARGET_REPOSITORY", "your-org/demo")
    monkeypatch.setenv("SOURCE_ISSUE_NUMBER", "7")

    assert (
        record_cli(
            ["--stage", "verifier", "--status", "dispatched", "--comment-running"]
        )
        == 0
    )
    assert called is False
    assert posted[0][0] == ("tok", "your-org/demo", 7, "verifier")


def test_record_cli_skips_without_a_pipeline_run_id(monkeypatch) -> None:
    """Recording without a correlation id would orphan a new pipeline row."""
    called = False

    def _fail(**_kwargs: object) -> bool:
        nonlocal called
        called = True
        return True

    monkeypatch.setattr("scripts.workflow_runs.__main__.record_from_env", _fail)
    monkeypatch.setenv("PIPELINE_RUN_ID", "   ")

    assert record_cli(["--stage", "verifier", "--status", "dispatched"]) == 0
    assert called is False


def test_lookup_pipeline_run_id_returns_existing_row(monkeypatch) -> None:
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._rest",
        lambda *_a, **_k: [{"pipeline_run_id": "11111111-1111-4111-8111-111111111111"}],
    )
    assert (
        lookup_pipeline_run_id(
            "your-org/demo",
            7,
            base_url="https://example.supabase.co",
            api_key="key",
        )
        == "11111111-1111-4111-8111-111111111111"
    )


def test_lookup_pipeline_run_id_rejects_bad_repo() -> None:
    assert (
        lookup_pipeline_run_id("../evil", 7, base_url="https://x", api_key="k") is None
    )


def test_lookup_pipeline_by_spec_pr_returns_issue(monkeypatch) -> None:
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._rest",
        lambda *_a, **_k: [
            {
                "pipeline_run_id": "11111111-1111-4111-8111-111111111111",
                "source_issue_number": 7,
            }
        ],
    )
    row = lookup_pipeline_by_spec_pr(
        "https://github.com/your-org/demo/pull/12",
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert row is not None
    assert row["pipeline_run_id"] == "11111111-1111-4111-8111-111111111111"
    assert row["source_issue_number"] == 7


def test_lookup_pipeline_by_spec_pr_rejects_non_github_url() -> None:
    assert (
        lookup_pipeline_by_spec_pr(
            "https://evil.example/pull/1",
            base_url="https://x",
            api_key="k",
        )
        is None
    )


def test_upsert_reuses_pipeline_for_same_issue(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    def fake_rest(_base, _key, method, path, **_kwargs):
        calls.append((method, path))
        if method == "GET" and "event_id=" in path:
            return []
        if (
            method == "GET"
            and "pipeline_run_id=eq." in path
            and "builder_pipeline_runs" in path
        ):
            return []
        if method == "GET" and "source_issue_number=eq.7" in path:
            return [{"pipeline_run_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}]
        if method == "GET" and "builder_workflow_runs" in path:
            return [{"stage": "issue_to_spec", "status": "completed"}]
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", fake_rest)
    event = build_lifecycle_event(
        stage="issue_to_spec",
        status="completed",
        repository="your-org/demo",
        source_issue_number=7,
        pipeline_run_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        spec_pr_url="https://github.com/your-org/demo/pull/12",
    )
    assert upsert_lifecycle_event(
        event, base_url="https://example.supabase.co", api_key="key"
    )
    patched = [path for method, path in calls if method == "PATCH"]
    assert any("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" in path for path in patched)
    assert not any("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb" in path for path in patched)


def _http_error(body: bytes) -> object:
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError

    return HTTPError(
        "https://example.supabase.co/rest/v1/builder_workflow_runs",
        409,
        "Conflict",
        Message(),
        BytesIO(body),
    )


def test_postgrest_error_detail_names_the_violated_constraint() -> None:
    """A bare 409 cannot say which of the five constraints fired."""
    import json

    detail = _postgrest_error_detail(
        _http_error(
            json.dumps(
                {
                    "code": "23503",
                    "message": "violates foreign key constraint",
                    "details": (
                        "Key (pipeline_run_id)=(abc) is not present "
                        'in table "builder_pipeline_runs".'
                    ),
                }
            ).encode()
        )
    )

    assert detail is not None
    assert "23503" in detail
    assert "builder_pipeline_runs" in detail


def test_postgrest_error_detail_redacts_and_tolerates_junk() -> None:
    import json

    assert _postgrest_error_detail(_http_error(b"<html>gateway timeout")) is None
    detail = _postgrest_error_detail(
        _http_error(json.dumps({"message": "token=ghs_deadbeef leaked"}).encode())
    )
    assert detail is not None
    assert "ghs_deadbeef" not in detail


def test_upsert_reuses_pipeline_on_unique_issue_conflict(monkeypatch) -> None:
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError

    calls: list[tuple[str, str]] = []
    issue_lookups = {"n": 0}

    def fake_rest(_base, _key, method, path, **_kwargs):
        calls.append((method, path))
        if method == "GET" and "event_id=" in path:
            return []
        if (
            method == "GET"
            and "pipeline_run_id=eq." in path
            and "builder_pipeline_runs" in path
        ):
            return []
        if method == "POST" and path == "builder_pipeline_runs":
            raise HTTPError(
                "https://example.supabase.co/rest/v1/builder_pipeline_runs",
                409,
                "Conflict",
                Message(),
                BytesIO(),
            )
        if method == "GET" and "source_issue_number=eq.7" in path:
            issue_lookups["n"] += 1
            if issue_lookups["n"] == 1:
                return []
            return [{"pipeline_run_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}]
        if method == "GET" and "builder_workflow_runs" in path:
            return [{"stage": "issue_to_spec", "status": "completed"}]
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", fake_rest)
    event = build_lifecycle_event(
        stage="spec_to_pr",
        status="in_progress",
        repository="your-org/demo",
        source_issue_number=7,
        pipeline_run_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    )
    assert upsert_lifecycle_event(
        event, base_url="https://example.supabase.co", api_key="key"
    )
    stage_posts = [
        path
        for method, path in calls
        if method == "POST" and "builder_workflow_runs" in path
    ]
    assert stage_posts
    patched = [path for method, path in calls if method == "PATCH"]
    assert any("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa" in path for path in patched)


@pytest.mark.parametrize(
    "stage", ["spec_to_pr", "code_review", "security_review", "verifier"]
)
@pytest.mark.parametrize("newest", [3, None])
def test_upsert_reports_on_the_newest_attempt(monkeypatch, stage, newest) -> None:
    """The dashboard owns attempt N; reporting 1 leaves that row reading Running."""
    stage_rows: list[dict[str, object]] = []

    def fake_rest(_base, _key, method, path, **kwargs):
        if method == "GET" and "event_id=" in path:
            return []
        if method == "GET" and "builder_pipeline_runs" in path:
            return [{"pipeline_run_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}]
        if method == "GET" and "select=attempt" in path:
            assert f"stage=eq.{stage}" in path
            return [{"attempt": newest}] if newest else []
        if method == "GET" and "builder_workflow_runs" in path:
            return [{"stage": stage, "status": "completed"}]
        if method == "POST" and "builder_workflow_runs" in path:
            stage_rows.append(kwargs["body"])
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", fake_rest)
    event = build_lifecycle_event(
        stage=stage,
        status="completed",
        repository="your-org/demo",
        source_issue_number=7,
        pipeline_run_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    )
    assert upsert_lifecycle_event(
        event, base_url="https://example.supabase.co", api_key="key"
    )
    assert [row["attempt"] for row in stage_rows] == [newest or 1]


def test_upsert_can_open_the_next_review_attempt(monkeypatch) -> None:
    stage_rows: list[dict[str, object]] = []

    def fake_rest(_base, _key, method, path, **kwargs):
        if method == "GET" and "event_id=" in path:
            return []
        if method == "GET" and "builder_pipeline_runs" in path:
            return [{"pipeline_run_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}]
        if method == "GET" and "select=attempt" in path:
            return [{"attempt": 1}]
        if method == "GET" and "builder_workflow_runs" in path:
            return [{"stage": "code_review", "status": "in_progress"}]
        if method == "POST" and "builder_workflow_runs" in path:
            stage_rows.append(kwargs["body"])
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", fake_rest)
    event = build_lifecycle_event(
        stage="code_review",
        status="in_progress",
        repository="your-org/demo",
        source_issue_number=7,
        pipeline_run_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        attempt=2,
    )
    assert upsert_lifecycle_event(
        event, base_url="https://example.supabase.co", api_key="key"
    )
    assert [row["attempt"] for row in stage_rows] == [2]


def test_upsert_merges_dispatch_inputs_instead_of_replacing(monkeypatch) -> None:
    """Agent running-sync must not wipe pr_number / feature_path on SDLC stages."""
    stage_rows: list[dict[str, object]] = []

    def fake_rest(_base, _key, method, path, **kwargs):
        if method == "GET" and "event_id=" in path:
            return []
        if method == "GET" and "builder_pipeline_runs" in path:
            return [{"pipeline_run_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"}]
        if method == "GET" and "select=attempt" in path:
            return [
                {
                    "attempt": 1,
                    "dispatch_inputs": {
                        "repository": "your-org/demo",
                        "pr_number": "34",
                        "feature_path": "openspec/changes/login",
                        "github_actor": "dev@example.com",
                    },
                }
            ]
        if method == "GET" and "builder_workflow_runs" in path:
            return [{"stage": "spec_to_pr", "status": "in_progress"}]
        if method == "POST" and "builder_workflow_runs" in path:
            stage_rows.append(kwargs["body"])
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", fake_rest)
    event = build_lifecycle_event(
        stage="spec_to_pr",
        status="in_progress",
        repository="your-org/demo",
        source_issue_number=7,
        pipeline_run_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        dispatch_inputs={
            "repository": "your-org/demo",
            "ci_browser_job_id": "11111111-1111-4111-8111-111111111111",
        },
    )
    assert upsert_lifecycle_event(
        event, base_url="https://example.supabase.co", api_key="key"
    )
    merged = stage_rows[0]["dispatch_inputs"]
    assert merged["pr_number"] == "34"
    assert merged["feature_path"] == "openspec/changes/login"
    assert merged["github_actor"] == "dev@example.com"
    assert merged["ci_browser_job_id"] == "11111111-1111-4111-8111-111111111111"


@pytest.mark.parametrize(
    ("run_url", "expected"),
    [
        ("https://github.com/your-org/your-repo/actions/runs/99", "99"),
        # Run not listed yet: no id beats this workflow's unrelated run id.
        (
            "https://github.com/your-org/your-repo/actions/workflows/verifier.yml",
            None,
        ),
    ],
)
def test_verifier_row_keeps_its_own_run_id(monkeypatch, run_url, expected) -> None:
    """The hub records the verifier, so GITHUB_RUN_ID here is the wrong run."""
    monkeypatch.setenv("GITHUB_REPOSITORY", "your-org/conductor")
    monkeypatch.setenv("GITHUB_RUN_ID", "33180165051")

    event = _with_github_defaults(
        build_lifecycle_event(
            stage="verifier",
            status="dispatched",
            repository="your-org/demo",
            source_issue_number=7,
            pipeline_run_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            github_run_url=run_url,
        )
    )

    assert event.github_run_id == expected
    assert event.github_run_url == run_url


def test_record_interactive_stage_reuses_lookup(monkeypatch) -> None:
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.lookup_pipeline_run_id",
        lambda *_a, **_k: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    )
    recorded = []
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.record_lifecycle_event",
        lambda event, **_k: recorded.append(event) or True,
    )

    run_id, ok = record_interactive_stage(
        stage="verifier",
        repository="your-org/demo",
        source_issue_number=7,
        created_by="web_quality_verify",
    )

    assert ok is True
    assert run_id == "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    assert recorded[0].stage == "verifier"
    assert recorded[0].pipeline_run_id == run_id


def test_record_interactive_stage_keeps_conversation_url(monkeypatch) -> None:
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.lookup_pipeline_run_id",
        lambda *_a, **_k: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    )
    recorded = []
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.record_lifecycle_event",
        lambda event, **_k: recorded.append(event) or True,
    )
    conversation = "https://conductor.example/conversations/1785146685.951229"

    record_interactive_stage(
        stage="issue_to_spec",
        repository="your-org/demo",
        source_issue_number=7,
        created_by="spec_agent",
        github_run_url=conversation,
    )

    assert recorded[0].github_run_url == conversation
    assert recorded[0].workflow_id == "spec_agent"


def test_record_cli_rejects_an_unknown_stage(monkeypatch) -> None:
    monkeypatch.setenv("PIPELINE_RUN_ID", "11111111-1111-4111-8111-111111111111")
    with pytest.raises(SystemExit):
        record_cli(["--stage", "not_a_stage", "--status", "dispatched"])


def test_record_quality_check_outcome_patches_existing_row(monkeypatch) -> None:
    patches: list[dict] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET" and "quality_check" in path:
            return [
                {
                    "id": "row-id",
                    "pipeline_run_id": "11111111-1111-4111-8111-111111111111",
                    "attempt": 1,
                    "started_at": "2026-08-28T10:00:00Z",
                }
            ]
        if method == "PATCH" and "builder_workflow_runs" in path:
            patches.append(body or {})
            return None
        if method == "GET" and "builder_workflow_runs" in path:
            return [
                {
                    "stage": "quality_check",
                    "status": "failed",
                    "attempt": 1,
                }
            ]
        if method == "PATCH" and "builder_pipeline_runs" in path:
            return None
        return None

    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)

    assert record_quality_check_outcome(
        status="failed",
        error_summary="Workflow stopped before completion",
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert patches
    assert patches[0]["status"] == "failed"
    assert patches[0]["error_summary"] == "Workflow stopped before completion"


def test_record_quality_check_outcome_merges_dispatch_inputs(monkeypatch) -> None:
    """Agent running-sync must not wipe repository off an existing dashboard row."""
    patches: list[dict] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET" and "quality_check" in path:
            return [
                {
                    "id": "row-id",
                    "pipeline_run_id": None,
                    "attempt": 1,
                    "started_at": "2026-09-09T10:00:00Z",
                    "dispatch_inputs": {
                        "repository": "your-org/your-website",
                        "mode": "explore",
                        "url": "https://staging.your-org.com",
                        "github_actor": "dev@example.com",
                        "timeout_seconds": "86400",
                    },
                }
            ]
        if method == "PATCH" and "builder_workflow_runs" in path:
            patches.append(body or {})
            return None
        return None

    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)

    assert record_quality_check_outcome(
        status="in_progress",
        dispatch_inputs={
            "mode": "explore",
            "url": "https://staging.your-org.com",
            "query": "walk the site",
            "ci_browser_job_id": "11111111-1111-4111-8111-111111111111",
        },
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert patches
    merged = patches[0]["dispatch_inputs"]
    assert merged["repository"] == "your-org/your-website"
    assert merged["github_actor"] == "dev@example.com"
    assert merged["timeout_seconds"] == "86400"
    assert merged["ci_browser_job_id"] == "11111111-1111-4111-8111-111111111111"
    assert patches[0]["status"] == "in_progress"


def test_record_quality_check_outcome_finds_row_by_dispatch_pipeline_id(
    monkeypatch,
) -> None:
    """Explore rows store the hub correlation id on dispatch_inputs, not the column."""
    patches: list[dict] = []
    queried: list[str] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        queried.append(path)
        if method == "GET" and "dispatch_inputs->>pipeline_run_id" in path:
            return [
                {
                    "id": "row-id",
                    "pipeline_run_id": None,
                    "attempt": 1,
                    "started_at": "2026-09-10T02:00:00Z",
                    "dispatch_inputs": {
                        "repository": "your-org/your-website",
                        "mode": "explore",
                        "pipeline_run_id": "11111111-1111-4111-8111-111111111119",
                    },
                }
            ]
        if method == "GET" and "builder_workflow_runs" in path:
            return []
        if method == "PATCH" and "builder_workflow_runs" in path:
            patches.append(body or {})
            return None
        return None

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)

    assert record_quality_check_outcome(
        status="in_progress",
        pipeline_run_id="11111111-1111-4111-8111-111111111119",
        dispatch_inputs={
            "mode": "explore",
            "ci_browser_job_id": "11111111-1111-4111-8111-111111111111",
        },
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert any("dispatch_inputs->>pipeline_run_id" in path for path in queried)
    assert patches
    assert patches[0]["status"] == "in_progress"
    assert (
        patches[0]["dispatch_inputs"]["pipeline_run_id"]
        == "11111111-1111-4111-8111-111111111119"
    )
    assert patches[0]["dispatch_inputs"]["repository"] == "your-org/your-website"


def test_record_quality_check_outcome_inserts_when_no_row_exists(monkeypatch) -> None:
    posts: list[dict] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET":
            return []
        if method == "POST" and path == "builder_workflow_runs":
            posts.append(body or {})
            return None
        return None

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.delenv("PIPELINE_RUN_ID", raising=False)
    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)

    assert record_quality_check_outcome(
        status="completed",
        pipeline_run_id="11111111-1111-4111-8111-111111111119",
        dispatch_inputs={
            "repository": "your-org/your-website",
            "mode": "explore",
            "url": "https://staging.your-org.com",
            "ci_browser_job_id": "11111111-1111-4111-8111-111111111111",
        },
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert posts
    assert posts[0]["stage"] == "quality_check"
    assert posts[0]["status"] == "completed"
    assert "pipeline_run_id" not in posts[0]
    assert posts[0]["dispatch_inputs"]["repository"] == "your-org/your-website"
    assert (
        posts[0]["dispatch_inputs"]["pipeline_run_id"]
        == "11111111-1111-4111-8111-111111111119"
    )


def test_record_cli_quality_check_uses_github_run_lookup(monkeypatch) -> None:
    calls: list[str] = []

    def _fake_record(*, status, **_kwargs):
        calls.append(status)
        return True

    monkeypatch.delenv("PIPELINE_RUN_ID", raising=False)
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setattr(
        "scripts.workflow_runs.__main__.record_quality_check_outcome",
        _fake_record,
    )

    assert record_cli(["--stage", "quality_check", "--status", "failed"]) == 0
    assert calls == ["failed"]


def test_cancel_active_stages_only_patches_unfinished_rows(monkeypatch) -> None:
    """A cancelled run must not overwrite a stage that already reported a result."""
    calls: list[tuple[str, str, dict | None]] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        calls.append((method, path, body))
        if method == "GET" and "select=stage,status" in path:
            return [
                {"stage": "issue_to_spec", "status": "completed", "attempt": 1},
                {"stage": "spec_to_pr", "status": "cancelled", "attempt": 1},
            ]
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)

    assert cancel_active_stages(
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        error_summary="Workflow run was cancelled",
        base_url="https://example.supabase.co",
        api_key="key",
    )

    stage_patch = next(
        (body, path)
        for method, path, body in calls
        if method == "PATCH" and "builder_workflow_runs" in path
    )
    assert stage_patch[0]["status"] == "cancelled"
    assert stage_patch[0]["finished_at"]
    # Terminal rows are excluded server-side, so a completed stage keeps its result.
    assert (
        "status=in.(queued,in_progress,waiting_for_merge,dispatched)" in stage_patch[1]
    )

    pipeline_patch = next(
        body
        for method, path, body in calls
        if method == "PATCH" and "builder_pipeline_runs" in path
    )
    assert pipeline_patch["overall_status"] == "cancelled"


def test_cancel_active_stages_reuses_the_pipeline_of_the_issue(monkeypatch) -> None:
    """Label-triggered runs carry no pipeline id; never mint a fresh pipeline."""
    monkeypatch.delenv("PIPELINE_RUN_ID", raising=False)
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.lookup_pipeline_run_id",
        lambda *_a, **_k: None,
    )

    def _explode(*_a, **_k):
        raise AssertionError("must not write without a pipeline to correlate")

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _explode)

    assert (
        cancel_active_stages(
            repository="your-org/demo",
            source_issue_number=7,
            base_url="https://example.supabase.co",
            api_key="key",
        )
        is False
    )


def test_record_cli_cancelled_sweeps_active_stages(monkeypatch) -> None:
    """--status cancelled works without PIPELINE_RUN_ID, unlike other statuses."""
    swept: list[str | None] = []

    monkeypatch.setenv("REPOSITORY", "your-org/demo")
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("PIPELINE_RUN_ID", "   ")
    monkeypatch.setattr(
        "scripts.workflow_runs.__main__.cancel_active_stages",
        lambda *, error_summary=None: swept.append(error_summary) or True,
    )

    assert record_cli(["--stage", "issue_to_spec", "--status", "cancelled"]) == 0
    assert swept == [None]


def test_quality_check_notify_dms_initiator_on_terminal_status(monkeypatch) -> None:
    """notify=True sends exactly one alert, enriched from the pipeline row."""
    events: list[object] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET" and "stage=eq.quality_check" in path:
            return [
                {
                    "id": "row-id",
                    "pipeline_run_id": "11111111-1111-4111-8111-111111111111",
                    "attempt": 1,
                    "started_at": "2026-09-14T10:00:00Z",
                    "dispatch_inputs": {"mode": "verify", "url": "https://x.ai"},
                }
            ]
        if method == "GET" and "select=stage,status,attempt" in path:
            return [{"stage": "quality_check", "status": "failed", "attempt": 1}]
        if method == "GET" and "builder_pipeline_runs" in path:
            return [
                {
                    "repository": "your-org/demo",
                    "source_issue_number": 7,
                    "source_issue_url": "https://github.com/your-org/demo/issues/7",
                    "created_by": "dev@example.com",
                    "spec_pr_url": "https://github.com/your-org/demo/pull/12",
                    "implementation_pr_url": None,
                }
            ]
        return None

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: events.append(event) or True,
    )

    assert record_quality_check_outcome(
        status="failed",
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        error_summary="agent blew up",
        notify=True,
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert len(events) == 1
    event = events[0]
    assert event.stage == "quality_check"
    assert event.status == "failed"
    assert event.created_by == "dev@example.com"
    assert event.repository == "your-org/demo"
    assert event.source_issue_number == 7
    assert event.spec_pr_url == "https://github.com/your-org/demo/pull/12"
    assert event.dispatch_inputs["mode"] == "verify"


def test_quality_check_notify_defaults_off(monkeypatch) -> None:
    """Dual-write callers keep the default so the user gets one alert."""
    calls: list[object] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET" and "stage=eq.quality_check" in path:
            return [
                {
                    "id": "row-id",
                    "pipeline_run_id": "11111111-1111-4111-8111-111111111111",
                    "attempt": 1,
                    "started_at": "2026-09-14T10:00:00Z",
                }
            ]
        if method == "GET" and "select=stage,status,attempt" in path:
            return [{"stage": "quality_check", "status": "completed", "attempt": 1}]
        return None

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: calls.append(event) or True,
    )

    assert record_quality_check_outcome(
        status="completed",
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert calls == []


def test_quality_check_notify_dms_non_terminal_transition(monkeypatch) -> None:
    """Non-terminal statuses DM once the stage actually moves."""
    calls: list[object] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET" and "stage=eq.quality_check" in path:
            return [
                {
                    "id": "row-id",
                    "pipeline_run_id": "11111111-1111-4111-8111-111111111111",
                    "status": "dispatched",
                    "attempt": 1,
                    "started_at": "2026-09-14T10:00:00Z",
                    "dispatch_inputs": {"mode": "verify"},
                }
            ]
        if method == "GET" and "select=stage,status,attempt" in path:
            return [{"stage": "quality_check", "status": "in_progress", "attempt": 1}]
        if method == "GET" and "builder_pipeline_runs" in path:
            return [
                {
                    "repository": "your-org/demo",
                    "source_issue_number": 7,
                    "created_by": "dev@example.com",
                }
            ]
        return None

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: calls.append(event) or True,
    )

    assert record_quality_check_outcome(
        status="in_progress",
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        notify=True,
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert len(calls) == 1
    assert calls[0].status == "in_progress"
    assert calls[0].created_by == "dev@example.com"


def test_quality_check_notify_skips_repeated_non_terminal_status(monkeypatch) -> None:
    """A repeated sync of the same status must not DM again."""
    calls: list[object] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET" and "stage=eq.quality_check" in path:
            return [
                {
                    "id": "row-id",
                    "pipeline_run_id": "11111111-1111-4111-8111-111111111111",
                    "status": "in_progress",
                    "attempt": 1,
                    "started_at": "2026-09-14T10:00:00Z",
                }
            ]
        return None

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: calls.append(event) or True,
    )

    assert record_quality_check_outcome(
        status="in_progress",
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        notify=True,
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert calls == []


def test_quality_check_notify_covers_issue_less_explore_runs(monkeypatch) -> None:
    """Explore checks without a source issue still alert the initiator."""
    events: list[object] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET" and "stage=eq.quality_check" in path:
            return [
                {
                    "id": "row-id",
                    "pipeline_run_id": None,
                    "attempt": 1,
                    "started_at": "2026-09-14T10:00:00Z",
                    "dispatch_inputs": {
                        "repository": "your-org/your-website",
                        "mode": "explore",
                        "url": "https://staging.your-org.com",
                    },
                }
            ]
        return None

    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: events.append(event) or True,
    )

    assert record_quality_check_outcome(
        status="completed",
        dispatch_inputs={"ci_browser_job_id": "job-1", "mode": "explore"},
        created_by="dev@example.com",
        notify=True,
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert len(events) == 1
    event = events[0]
    assert event.stage == "quality_check"
    assert event.repository == "your-org/your-website"
    assert event.source_issue_number == 0
    assert event.created_by == "dev@example.com"
    assert event.dispatch_inputs["url"] == "https://staging.your-org.com"


def test_cancel_active_stages_alerts_initiator_per_swept_stage(monkeypatch) -> None:
    events: list[object] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET" and "select=id,stage,status" in path:
            return [
                {
                    "id": "row-1",
                    "stage": "spec_to_pr",
                    "status": "in_progress",
                    "github_run_url": "https://github.com/your-org/demo/actions/runs/9",
                    "dispatch_inputs": {"repository": "your-org/demo"},
                },
                {
                    "id": "row-2",
                    "stage": "spec_to_pr",
                    "status": "dispatched",
                    "github_run_url": None,
                    "dispatch_inputs": {},
                },
            ]
        if method == "GET" and "select=stage,status,attempt" in path:
            return [{"stage": "spec_to_pr", "status": "cancelled", "attempt": 1}]
        if method == "GET" and "builder_pipeline_runs" in path:
            return [
                {
                    "repository": "your-org/demo",
                    "source_issue_number": 7,
                    "source_issue_url": "https://github.com/your-org/demo/issues/7",
                    "created_by": "dev@example.com",
                    "spec_pr_url": None,
                    "implementation_pr_url": None,
                }
            ]
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: events.append(event) or True,
    )

    assert cancel_active_stages(
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        error_summary="Workflow run was cancelled",
        base_url="https://example.supabase.co",
        api_key="key",
    )
    # One alert per stage even when the sweep cancelled several attempts.
    assert len(events) == 1
    event = events[0]
    assert event.stage == "spec_to_pr"
    assert event.status == "cancelled"
    assert event.created_by == "dev@example.com"
    assert event.repository == "your-org/demo"
    assert event.source_issue_number == 7
    assert event.error_summary == "Workflow run was cancelled"


def test_cancel_active_stages_skips_alert_when_nothing_was_swept(monkeypatch) -> None:
    calls: list[object] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET" and "select=id,stage,status" in path:
            return []
        if method == "GET" and "select=stage,status,attempt" in path:
            return [{"stage": "spec_to_pr", "status": "completed", "attempt": 1}]
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: calls.append(event) or True,
    )

    assert cancel_active_stages(
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert calls == []


def _lifecycle_rest(latest_status: str | None, events: list[object]):
    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "GET" and "event_id=eq." in path:
            return []
        if method == "GET" and "builder_pipeline_runs" in path:
            return [{"id": "pipeline-row"}]
        if method == "GET" and "stage=eq.spec_to_pr" in path:
            if latest_status is None:
                return []
            return [
                {
                    "attempt": 1,
                    "status": latest_status,
                    "dispatch_inputs": {"repository": "your-org/demo"},
                }
            ]
        if method == "GET" and "select=stage,status,attempt" in path:
            return [{"stage": "spec_to_pr", "status": "in_progress", "attempt": 1}]
        return None

    return _fake_rest


def _lifecycle_event(status: str):
    return build_lifecycle_event(
        stage="spec_to_pr",
        status=status,
        repository="your-org/demo",
        source_issue_number=7,
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        created_by="dev@example.com",
    )


def test_lifecycle_event_dms_non_terminal_transition(monkeypatch) -> None:
    events: list[object] = []
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._rest", _lifecycle_rest("dispatched", events)
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: events.append(event) or True,
    )

    assert record_lifecycle_event(
        _lifecycle_event("in_progress"),
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert len(events) == 1
    assert events[0].status == "in_progress"
    assert events[0].stage == "spec_to_pr"


def test_lifecycle_event_dms_first_record_of_a_stage(monkeypatch) -> None:
    events: list[object] = []
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._rest", _lifecycle_rest(None, events)
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: events.append(event) or True,
    )

    assert record_lifecycle_event(
        _lifecycle_event("dispatched"),
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert len(events) == 1
    assert events[0].status == "dispatched"


def test_lifecycle_event_skips_repeated_non_terminal_status(monkeypatch) -> None:
    events: list[object] = []
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._rest",
        _lifecycle_rest("in_progress", events),
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: events.append(event) or True,
    )

    assert record_lifecycle_event(
        _lifecycle_event("in_progress"),
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert events == []


def test_lifecycle_event_terminal_status_always_dms(monkeypatch) -> None:
    """Terminal alerts fire even when the row already shows the same status.

    Builder Stop writes ``cancelled`` on the row before the agent sync lands;
    the initiator must still hear about it.
    """
    events: list[object] = []
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._rest",
        _lifecycle_rest("completed", events),
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.notify_workflow_finished",
        lambda event: events.append(event) or True,
    )

    assert record_lifecycle_event(
        _lifecycle_event("completed"),
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert len(events) == 1
    assert events[0].status == "completed"


def test_previous_stages_orders_sdlc() -> None:
    assert previous_stages("issue_to_spec") == ()
    assert previous_stages("spec_to_pr") == ("issue_to_spec",)
    assert previous_stages("code_review") == ("issue_to_spec", "spec_to_pr")


def test_cancel_superseded_stops_previous_ci_and_conversation_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    github_cancels: list[tuple[str, str, str]] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        calls.append((method, path, body))
        if method == "GET" and "builder_workflow_runs" in path:
            return [
                {
                    "id": "row-1",
                    "stage": "issue_to_spec",
                    "status": "in_progress",
                    "github_run_id": "91",
                    "github_run_url": (
                        "https://github.com/your-org/conductor/actions/runs/91"
                    ),
                    "dispatch_inputs": {
                        "ci_browser_job_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
                    },
                },
                {
                    "id": "row-2",
                    "stage": "issue_to_spec",
                    "status": "in_progress",
                    "github_run_url": (
                        "https://conductor.example/conversations/1785146685.951229"
                    ),
                    "dispatch_inputs": {},
                },
            ]
        if method == "GET" and "select=stage,status,attempt" in path:
            return [
                {"stage": "issue_to_spec", "status": "cancelled", "attempt": 1},
                {"stage": "spec_to_pr", "status": "completed", "attempt": 1},
            ]
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._cancel_github_actions_run",
        lambda owner, repo, run_id: github_cancels.append((owner, repo, run_id)),
    )

    assert cancel_superseded_stage_jobs(
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        done_stage="spec_to_pr",
        status="completed",
        keep_job_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        base_url="https://example.supabase.co",
        api_key="key",
    )

    job_patch = next(
        path
        for method, path, _body in calls
        if method == "PATCH" and "ci_browser_jobs" in path
    )
    assert "dashboard->>stage=eq.issue_to_spec" in job_patch
    assert "id=neq.bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb" in job_patch

    slack_paths = [
        path
        for method, path, _body in calls
        if method == "PATCH" and "slack_in_flight_turns" in path
    ]
    assert any("1785146685.951229" in path for path in slack_paths)

    stage_patch = next(
        (body, path)
        for method, path, body in calls
        if method == "PATCH"
        and "builder_workflow_runs" in path
        and body
        and body.get("status") == "cancelled"
    )
    assert "stage=in.(issue_to_spec)" in stage_patch[1]
    assert "status=in.(queued,in_progress,dispatched)" in stage_patch[1]
    assert "waiting_for_merge" not in stage_patch[1]
    assert github_cancels == [("your-org", "conductor", "91")]


def test_cancel_superseded_skips_when_stage_has_no_previous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        calls.append((method, path))
        return []

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)

    assert cancel_superseded_stage_jobs(
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        done_stage="issue_to_spec",
        status="completed",
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert any(
        method == "PATCH" and "ci_browser_jobs" in path for method, path in calls
    )
    assert not any(
        method == "PATCH" and "builder_workflow_runs" in path for method, path in calls
    )


def test_cancel_superseded_also_patches_jobs_by_issue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        calls.append((method, path))
        if method == "GET" and "builder_pipeline_runs" in path:
            return [
                {"pipeline_run_id": "11111111-1111-4111-8111-111111111111"},
                {"pipeline_run_id": "22222222-2222-4222-8222-222222222222"},
            ]
        if method == "GET" and "builder_workflow_runs" in path:
            if "22222222-2222-4222-8222-222222222222" in path:
                return [
                    {
                        "id": "row-fork",
                        "stage": "issue_to_spec",
                        "status": "in_progress",
                        "github_run_url": (
                            "https://conductor.example/conversations/1785146685.fork"
                        ),
                        "dispatch_inputs": {},
                    }
                ]
            return []
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._cancel_github_actions_run",
        lambda *_a, **_k: None,
    )

    assert cancel_superseded_stage_jobs(
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        done_stage="spec_to_pr",
        status="completed",
        repository="your-org/demo",
        source_issue_number=7,
        base_url="https://example.supabase.co",
        api_key="key",
    )

    job_paths = [
        path
        for method, path in calls
        if method == "PATCH" and "ci_browser_jobs" in path
    ]
    assert any("dashboard->>pipeline_run_id=" in path for path in job_paths)
    assert any(
        "dashboard->>repository=eq.your-org%2Fdemo" in path
        and "dashboard->>source_issue_number=eq.7" in path
        for path in job_paths
    )
    slack_paths = [
        path
        for method, path in calls
        if method == "PATCH" and "slack_in_flight_turns" in path
    ]
    assert any("1785146685.fork" in path for path in slack_paths)


def test_stage_deliverable_exists_reads_pipeline_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._lookup_pipeline_row",
        lambda **_k: {
            "pipeline_run_id": "pipe",
            "spec_pr_url": "https://github.com/your-org/demo/pull/12",
            "implementation_pr_url": None,
        },
    )
    assert stage_deliverable_exists("issue_to_spec", "your-org/demo", 7) is True
    assert stage_deliverable_exists("spec_to_pr", "your-org/demo", 7) is False


def test_claim_interactive_skips_ci_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "src.utils.issue_to_pr_ci_mode.is_ci_mode",
        lambda: True,
    )
    recorded: list[dict] = []
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.record_interactive_stage",
        lambda **kwargs: recorded.append(kwargs) or ("pipe", True),
    )
    claim_interactive_builder_stage(
        repository="your-org/demo",
        source_issue_number=7,
        stage="issue_to_spec",
    )
    assert recorded == []


def test_claim_interactive_stops_when_spec_pr_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancelled: list[dict] = []
    slack: list[str] = []
    recorded: list[dict] = []

    monkeypatch.setattr(
        "src.utils.issue_to_pr_ci_mode.is_ci_mode",
        lambda: False,
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._interactive_conversation_url",
        lambda: "https://conductor.example/conversations/abc.thread",
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._lookup_pipeline_row",
        lambda **_k: {
            "pipeline_run_id": "pipe",
            "spec_pr_url": "https://github.com/your-org/demo/pull/12",
        },
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.cancel_superseded_stage_jobs",
        lambda **kwargs: cancelled.append(kwargs) or True,
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.record_interactive_stage",
        lambda **kwargs: recorded.append(kwargs) or ("pipe", True),
    )

    def _fake_rest(_base, _key, method, path, *, body=None, **_kwargs):
        if method == "PATCH" and "slack_in_flight_turns" in path:
            slack.append(path)
        return None

    monkeypatch.setattr("scripts.workflow_runs.recorder._rest", _fake_rest)

    claim_interactive_builder_stage(
        repository="your-org/demo",
        source_issue_number=7,
        stage="issue_to_spec",
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert recorded == []
    assert cancelled[0]["done_stage"] == "issue_to_spec"
    assert cancelled[0]["status"] == "completed"
    assert any("abc.thread" in path for path in slack)


def test_claim_interactive_records_in_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[dict] = []
    monkeypatch.setattr(
        "src.utils.issue_to_pr_ci_mode.is_ci_mode",
        lambda: False,
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._interactive_conversation_url",
        lambda: "https://conductor.example/conversations/abc.thread",
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder._lookup_pipeline_row",
        lambda **_k: {"pipeline_run_id": "pipe", "spec_pr_url": None},
    )
    monkeypatch.setattr(
        "scripts.workflow_runs.recorder.record_interactive_stage",
        lambda **kwargs: recorded.append(kwargs) or ("pipe", True),
    )

    claim_interactive_builder_stage(
        repository="your-org/demo",
        source_issue_number=7,
        stage="issue_to_spec",
        base_url="https://example.supabase.co",
        api_key="key",
    )
    assert recorded[0]["status"] == "in_progress"
    assert recorded[0]["github_run_url"].endswith("/conversations/abc.thread")
    assert recorded[0]["stage"] == "issue_to_spec"
