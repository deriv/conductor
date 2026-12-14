"""Tests for builder workflow Slack DMs."""

from __future__ import annotations

import json
from io import BytesIO
from urllib.error import HTTPError

from scripts.workflow_runs.recorder import LifecycleEvent, build_lifecycle_event
from scripts.workflow_runs.slack_notify import (
    _message_text,
    is_machine_actor,
    notify_workflow_finished,
    should_notify,
)


def _event(**kwargs: object):
    defaults = {
        "stage": "issue_to_spec",
        "status": "completed",
        "repository": "your-org/demo",
        "source_issue_number": 7,
        "pipeline_run_id": "11111111-1111-4111-8111-111111111111",
        "created_by": "dev@example.com",
        "github_run_url": "https://github.com/your-org/conductor/actions/runs/1",
        "spec_pr_url": "https://github.com/your-org/demo/pull/12",
    }
    defaults.update(kwargs)
    return build_lifecycle_event(**defaults)  # type: ignore[arg-type]


def test_should_notify_covers_status_updates_for_builder_stages() -> None:
    assert should_notify(_event())
    assert should_notify(_event(status="in_progress"))
    assert should_notify(_event(status="dispatched", stage="verifier"))
    assert should_notify(_event(stage="verifier", status="failed"))
    # "unknown" means the recorder could not determine an outcome — never DM.
    assert not should_notify(_event(status="unknown"))
    assert should_notify(
        _event(
            stage="quality_check",
            status="completed",
            dispatch_inputs={"mode": "verify"},
        )
    )
    # Explore checks DM a human initiator (dashboard / dispatch) at every
    # status, but machine-run sweeps stay quiet.
    assert should_notify(_event(stage="quality_check", status="completed"))
    assert should_notify(_event(stage="quality_check", status="in_progress"))
    assert not should_notify(
        _event(
            stage="quality_check",
            status="in_progress",
            created_by="github-actions",
        )
    )
    assert not should_notify(
        _event(stage="quality_check", status="completed", created_by=None)
    )


def test_message_text_marks_non_terminal_as_update() -> None:
    text = _message_text(_event(status="in_progress", stage="spec_to_pr"))
    assert "*Spec to PR* update: `in_progress`" in text


def test_message_text_links_target_for_issue_less_explore() -> None:
    event = LifecycleEvent(
        event_id="e1",
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        stage="quality_check",
        status="completed",
        repository="your-org/your-website",
        source_issue_number=0,
        timestamp="2026-09-14T00:00:00Z",
        dispatch_inputs={"url": "https://staging.your-org.com"},
    )
    text = _message_text(event)
    assert "*Quality Check* finished: `completed`" in text
    assert "your-org/your-website" in text
    assert "Target: https://staging.your-org.com" in text
    assert "issues/0" not in text
    assert "Open in Builder" not in text


def test_is_machine_actor() -> None:
    assert is_machine_actor("github-actions")
    assert is_machine_actor("conductor[bot]")
    assert not is_machine_actor("dev@example.com")
    assert not is_machine_actor("bob")


def test_notify_skips_without_token(monkeypatch) -> None:
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    assert notify_workflow_finished(_event()) is False


def test_notify_dms_user_looked_up_by_email(monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []

    class _Resp:
        def __init__(self, payload: dict) -> None:
            self._payload = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def fake_urlopen(req, timeout=10):  # noqa: ARG001
        url = req.full_url
        body = json.loads(req.data.decode("utf-8")) if req.data else {}
        calls.append((url, body))
        if url.endswith("users.lookupByEmail"):
            assert body == {"email": "dev@example.com"}
            assert req.get_header("Authorization") == "Bearer xoxb-test"
            return _Resp({"ok": True, "user": {"id": "U123"}})
        if url.endswith("conversations.open"):
            assert body == {"users": "U123"}
            return _Resp({"ok": True, "channel": {"id": "D456"}})
        if url.endswith("chat.postMessage"):
            assert body["channel"] == "D456"
            assert "*Issue to Spec* finished: `completed`" in body["text"]
            assert "your-org/demo#7" in body["text"]
            assert "https://github.com/your-org/demo/pull/12" in body["text"]
            assert (
                "your-conductor-instance/builder/your-org/demo/issues/7" in body["text"]
            )
            return _Resp({"ok": True, "ts": "1.2"})
        raise AssertionError(url)

    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setattr(
        "scripts.workflow_runs.slack_notify.request.urlopen", fake_urlopen
    )
    assert notify_workflow_finished(_event()) is True
    assert [url.rsplit("/", 1)[-1] for url, _ in calls] == [
        "users.lookupByEmail",
        "conversations.open",
        "chat.postMessage",
    ]


def test_notify_skips_when_slack_user_missing(monkeypatch) -> None:
    def fake_urlopen(req, timeout=10):  # noqa: ARG001
        raise HTTPError(req.full_url, 404, "nope", hdrs=None, fp=BytesIO())

    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setattr(
        "scripts.workflow_runs.slack_notify.request.urlopen", fake_urlopen
    )
    assert notify_workflow_finished(_event()) is False
