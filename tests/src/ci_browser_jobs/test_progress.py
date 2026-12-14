"""Unit tests for CI browser live-thinking snapshots."""

from __future__ import annotations

from types import SimpleNamespace

from src.ci_browser_jobs.progress import JobProgress, ingest_event


def test_thinking_and_tool_become_one_snapshot() -> None:
    progress = JobProgress()
    ingest_event(
        progress,
        SimpleNamespace(
            content=SimpleNamespace(
                parts=[
                    SimpleNamespace(
                        text="Checking specs", thought=True, function_call=None
                    )
                ]
            )
        ),
    )
    ingest_event(
        progress,
        SimpleNamespace(
            content=SimpleNamespace(
                parts=[
                    SimpleNamespace(
                        text=None,
                        thought=False,
                        function_call=SimpleNamespace(name="get_github_issue"),
                    )
                ]
            )
        ),
    )
    snapshot = progress.snapshot()
    assert snapshot["kind"] == "tool"
    assert snapshot["current"] == "get github issue"
    assert snapshot["steps"][0]["kind"] == "thinking"
    assert snapshot["steps"][-1]["kind"] == "tool"


def test_resume_seed_keeps_prior_steps() -> None:
    progress = JobProgress.from_snapshot(
        {
            "kind": "tool",
            "current": "get github issue",
            "steps": [{"kind": "tool", "title": "get github issue"}],
        }
    )
    progress.add_thinking("Opening the spec PR")
    snapshot = progress.snapshot()
    assert snapshot["steps"][0]["title"] == "get github issue"
    assert "Opening the spec PR" in snapshot["current"]


def test_user_role_and_final_response_are_ignored() -> None:
    progress = JobProgress()
    ingest_event(
        progress,
        SimpleNamespace(
            is_final_response=lambda: False,
            content=SimpleNamespace(
                role="user",
                parts=[
                    SimpleNamespace(
                        text="ORIGINAL PROMPT", thought=False, function_call=None
                    )
                ],
            ),
        ),
    )
    ingest_event(
        progress,
        SimpleNamespace(
            is_final_response=lambda: True,
            content=SimpleNamespace(
                role="model",
                parts=[
                    SimpleNamespace(
                        text="Final report", thought=False, function_call=None
                    )
                ],
            ),
        ),
    )
    assert progress.snapshot()["current"] == ""
    assert progress.snapshot()["steps"] == []


def test_debounce_collapses_bursts() -> None:
    progress = JobProgress()
    progress.add_thinking("one")
    first = progress.take_if_due(10.0)
    assert first is not None
    progress.add_thinking("two")
    assert progress.take_if_due(10.1) is None
    second = progress.take_if_due(10.1, force=True)
    assert second is not None
    assert "two" in second["current"]
