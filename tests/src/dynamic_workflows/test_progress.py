"""Tests for Slack plan-block and thread-status progress reporting."""

from __future__ import annotations

from typing import Any

import pytest

from src.dynamic_workflows.executor import WorkflowProgress
from src.dynamic_workflows.models import NodeResult, NodeStatus
from src.dynamic_workflows.progress import SlackWorkflowProgress


class _FakeSlack:
    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []
        self.statuses: list[dict[str, Any]] = []

    def chat_postMessage(self, **kwargs: Any) -> dict[str, str]:
        self.posts.append(kwargs)
        return {"ts": "111.222"}

    def chat_update(self, **kwargs: Any) -> dict[str, str]:
        self.updates.append(kwargs)
        return {"ts": kwargs["ts"]}

    def assistant_threads_setStatus(self, **kwargs: Any) -> None:
        self.statuses.append(kwargs)


def _progress(*states: tuple[str, NodeStatus]) -> WorkflowProgress:
    return WorkflowProgress(
        workflow_id="wf-1",
        goal="Investigate checkout latency.",
        node_states=[
            NodeResult(node_id=node_id, agent_id="system_analysis_agent", status=status)
            for node_id, status in states
        ],
    )


@pytest.mark.asyncio
async def test_progress_posts_plan_block_then_updates_and_sets_status() -> None:
    client = _FakeSlack()
    reporter = SlackWorkflowProgress(
        client=client,
        channel_id="C123",
        thread_ts="222.333",
        status_enabled=True,
    )

    await reporter(
        _progress(("scan", NodeStatus.RUNNING), ("correlate", NodeStatus.PENDING))
    )
    await reporter(
        _progress(("scan", NodeStatus.SUCCEEDED), ("correlate", NodeStatus.RUNNING))
    )
    await reporter(
        _progress(("scan", NodeStatus.SUCCEEDED), ("correlate", NodeStatus.SUCCEEDED))
    )

    assert len(client.posts) == 1
    first_tasks = client.posts[0]["blocks"][0]["tasks"]
    assert first_tasks[0]["task_id"] == "scan"
    assert first_tasks[0]["status"] == "in_progress"
    assert first_tasks[1]["status"] == "pending"

    assert len(client.updates) == 2
    last_tasks = client.updates[-1]["blocks"][0]["tasks"]
    assert [task["status"] for task in last_tasks] == ["complete", "complete"]

    assert client.statuses[0]["status"].startswith("Running scan")
    assert client.statuses[-1]["status"] == ""


@pytest.mark.asyncio
async def test_progress_is_noop_without_thread() -> None:
    client = _FakeSlack()
    reporter = SlackWorkflowProgress(
        client=client,
        channel_id=None,
        thread_ts=None,
        status_enabled=True,
    )
    await reporter(_progress(("scan", NodeStatus.RUNNING)))
    assert client.posts == []
    assert client.statuses == []
