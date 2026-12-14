"""Unit tests for the ci_browser_jobs submit-and-poll client."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from scripts.ci_browser_jobs.client import (
    STALE_AFTER_SECONDS,
    CiBrowserJobError,
    poll_job,
    run_job,
    submit_job,
)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("CORE_AUTOMATION_SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("CORE_AUTOMATION_SUPABASE_API_KEY", "fake-service-role-key")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("CI_BROWSER_WAIT", raising=False)


def test_get_client_raises_when_credentials_missing(monkeypatch) -> None:
    monkeypatch.delenv("CORE_AUTOMATION_SUPABASE_API_KEY", raising=False)

    with pytest.raises(CiBrowserJobError, match="CORE_AUTOMATION_SUPABASE"):
        submit_job("do a thing", force_agent="discovery_agent")


def test_submit_job_inserts_row_and_returns_id() -> None:
    client = MagicMock()
    client.table.return_value.insert.return_value.execute.return_value = (
        SimpleNamespace(data=[{"id": "job-1"}])
    )

    with patch(
        "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
    ):
        job_id = submit_job(
            "explore the site", force_agent="discovery_agent", created_by="ci-bot"
        )

    assert job_id == "job-1"  # nosec
    client.table.return_value.insert.assert_called_once_with(
        {
            "force_agent": "discovery_agent",
            "prompt": "explore the site",
            "created_by": "ci-bot",
        }
    )


def test_submit_job_raises_when_no_row_returned() -> None:
    client = MagicMock()
    client.table.return_value.insert.return_value.execute.return_value = (
        SimpleNamespace(data=[])
    )

    with patch(
        "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
    ):
        with pytest.raises(CiBrowserJobError, match="no row returned"):
            submit_job("explore the site", force_agent="discovery_agent")


def test_poll_job_returns_result_once_terminal() -> None:
    client = MagicMock()
    responses = [
        SimpleNamespace(data={"status": "pending", "result_text": None}),
        SimpleNamespace(data={"status": "completed", "result_text": "all good"}),
    ]
    client.rpc.return_value.execute.side_effect = responses

    with (
        patch(
            "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
        ),
        patch("scripts.ci_browser_jobs.client.time.sleep"),
    ):
        result = poll_job("job-1", timeout_s=5, poll_interval_s=0)

    assert result.status == "completed"  # nosec
    assert result.result_text == "all good"  # nosec
    assert result.success is True  # nosec
    client.rpc.assert_called_with(
        "ci_browser_jobs_poll_status",
        {
            "p_job_id": "job-1",
            "p_stale_after_seconds": STALE_AFTER_SECONDS,
        },
    )


def test_poll_job_treats_cancelled_as_terminal() -> None:
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(
        data={"status": "cancelled", "result_text": "Stopped from Builder"}
    )

    with patch(
        "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
    ):
        result = poll_job("job-1", timeout_s=5, poll_interval_s=0)

    assert result.status == "cancelled"  # nosec
    assert result.success is False  # nosec


def test_poll_job_fails_when_pending_goes_stale() -> None:
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(
        data={
            "status": "failed",
            "result_text": "Timed out waiting for conductor-server to claim the job",
        }
    )

    with patch(
        "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
    ):
        result = poll_job("job-1", timeout_s=5, poll_interval_s=0)

    assert result.status == "failed"  # nosec
    assert "claim" in result.result_text  # nosec
    assert result.success is False  # nosec


def test_poll_job_keeps_polling_when_interrupted() -> None:
    """Deploy handoff is not terminal — GitHub Actions waits for the new replica."""
    client = MagicMock()
    responses = [
        SimpleNamespace(data={"status": "running", "result_text": None}),
        SimpleNamespace(data={"status": "interrupted", "result_text": None}),
        SimpleNamespace(data={"status": "completed", "result_text": "resumed"}),
    ]
    client.rpc.return_value.execute.side_effect = responses

    with (
        patch(
            "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
        ),
        patch("scripts.ci_browser_jobs.client.time.sleep"),
    ):
        result = poll_job("job-1", timeout_s=5, poll_interval_s=0)

    assert result.status == "completed"  # nosec
    assert result.result_text == "resumed"  # nosec
    assert result.success is True  # nosec


def test_poll_job_fails_when_running_heartbeat_goes_stale() -> None:
    client = MagicMock()
    responses = [
        SimpleNamespace(data={"status": "running", "result_text": None}),
        SimpleNamespace(
            data={
                "status": "failed",
                "result_text": "conductor-server stopped heartbeating this job",
            }
        ),
    ]
    client.rpc.return_value.execute.side_effect = responses

    with (
        patch(
            "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
        ),
        patch("scripts.ci_browser_jobs.client.time.sleep"),
    ):
        result = poll_job("job-1", timeout_s=5, poll_interval_s=0)

    assert result.status == "failed"  # nosec
    assert "heartbeating" in result.result_text  # nosec


def test_poll_job_accepts_list_encoded_rpc_row() -> None:
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(
        data=[{"status": "failed", "result_text": "redeploying"}]
    )

    with patch(
        "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
    ):
        result = poll_job("job-1", timeout_s=5, poll_interval_s=0)

    assert result.status == "failed"  # nosec
    assert result.result_text == "redeploying"  # nosec


def test_poll_job_raises_when_row_missing() -> None:
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(data=None)

    with patch(
        "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
    ):
        with pytest.raises(CiBrowserJobError, match="not found"):
            poll_job("job-missing", timeout_s=5, poll_interval_s=0)


def test_poll_job_stops_when_predicate_is_true() -> None:
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(
        data={"status": "running", "result_text": None}
    )

    with (
        patch(
            "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
        ),
        patch("scripts.ci_browser_jobs.client.time.sleep"),
    ):
        result = poll_job(
            "job-1",
            timeout_s=5,
            poll_interval_s=0,
            stop_when=lambda: True,
        )

    assert result.status == "completed"  # nosec
    assert result.success is True  # nosec


def test_poll_job_times_out() -> None:
    client = MagicMock()
    client.rpc.return_value.execute.return_value = SimpleNamespace(
        data={"status": "running", "result_text": None}
    )

    with (
        patch(
            "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
        ),
        patch("scripts.ci_browser_jobs.client.time.sleep"),
        patch(
            "scripts.ci_browser_jobs.client.time.monotonic",
            side_effect=[0, 1, 2, 999],
        ),
    ):
        with pytest.raises(CiBrowserJobError, match="Timed out"):
            poll_job("job-1", timeout_s=5, poll_interval_s=0)


def test_run_job_submits_then_polls() -> None:
    client = MagicMock()
    client.table.return_value.insert.return_value.execute.return_value = (
        SimpleNamespace(data=[{"id": "job-1"}])
    )
    client.rpc.return_value.execute.return_value = SimpleNamespace(
        data={"status": "failed", "result_text": "error"}
    )

    with (
        patch(
            "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
        ),
        patch("scripts.ci_browser_jobs.client.time.sleep"),
    ):
        result = run_job("do a thing", force_agent="spec_agent", timeout_s=5)

    assert result.job_id == "job-1"  # nosec
    assert result.success is False  # nosec


def test_should_wait_is_false_on_github_actions(monkeypatch) -> None:
    from scripts.ci_browser_jobs.client import should_wait

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert should_wait() is False  # nosec
    monkeypatch.setenv("CI_BROWSER_WAIT", "true")
    assert should_wait() is True  # nosec


def test_run_job_returns_queued_without_polling_when_wait_is_false() -> None:
    client = MagicMock()
    client.table.return_value.insert.return_value.execute.return_value = (
        SimpleNamespace(data=[{"id": "job-1"}])
    )

    with patch(
        "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
    ):
        result = run_job("do a thing", force_agent="spec_agent", wait=False)

    assert result.queued is True  # nosec
    assert result.status == "pending"  # nosec
    client.rpc.assert_not_called()


def test_run_job_writes_job_id_before_polling(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    output = tmp_path / "github_output"
    output.write_text("")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    client = MagicMock()
    client.table.return_value.insert.return_value.execute.return_value = (
        SimpleNamespace(data=[{"id": "job-1"}])
    )

    with patch(
        "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
    ):
        run_job("do a thing", force_agent="spec_agent", wait=False)

    assert "job_id=job-1" in output.read_text()


def test_submit_job_stores_dashboard_payload() -> None:
    from scripts.ci_browser_jobs.client import build_dashboard

    client = MagicMock()
    client.table.return_value.insert.return_value.execute.return_value = (
        SimpleNamespace(data=[{"id": "job-1"}])
    )

    with patch(
        "scripts.ci_browser_jobs.client.create_patched_client", return_value=client
    ):
        submit_job(
            "do a thing",
            force_agent="spec_agent",
            dashboard=build_dashboard(
                kind="spec_to_pr",
                stage="spec_to_pr",
                repository="your-org/demo",
                source_issue_number=7,
                check_run={"id": 99, "owner": "your-org", "repo": "demo"},
            ),
        )

    inserted = client.table.return_value.insert.call_args.args[0]
    assert inserted["dashboard"]["kind"] == "spec_to_pr"  # nosec
    assert inserted["dashboard"]["source_issue_number"] == 7  # nosec
    assert inserted["dashboard"]["check_run"]["id"] == 99  # nosec
