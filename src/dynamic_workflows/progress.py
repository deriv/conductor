"""Slack plan-block and thread-status updates for a running workflow."""

from __future__ import annotations

import asyncio
from typing import Any

from src.dynamic_workflows.executor import WorkflowProgress
from src.dynamic_workflows.models import NodeStatus
from src.logging import get_logger

logger = get_logger(__name__)

_SLACK_STATUS: dict[NodeStatus, str] = {
    NodeStatus.PENDING: "pending",
    NodeStatus.RUNNING: "in_progress",
    NodeStatus.SUCCEEDED: "complete",
    NodeStatus.FAILED: "error",
    NodeStatus.BLOCKED: "error",
}
_MAX_STATUS_LENGTH = 50


class SlackWorkflowProgress:
    """Post one plan block, then mutate it as nodes start and finish."""

    def __init__(
        self,
        *,
        client: Any,
        channel_id: str | None,
        thread_ts: str | None,
        status_enabled: bool = True,
    ) -> None:
        self._client = client
        self._channel_id = channel_id
        self._thread_ts = thread_ts
        self._status_enabled = status_enabled
        self._plan_ts: str | None = None

    async def __call__(self, progress: WorkflowProgress) -> None:
        if not self._channel_id or not self._thread_ts or self._client is None:
            return
        tasks = [_task(item) for item in progress.node_states]
        title = _title(progress)
        await asyncio.to_thread(self._publish_plan, tasks, title)
        if self._status_enabled:
            await asyncio.to_thread(self._set_status, _status_text(progress))

    def _publish_plan(self, tasks: list[dict[str, Any]], title: str) -> None:
        payload = {
            "channel": self._channel_id,
            "text": title,
            "blocks": [{"type": "plan", "title": title, "tasks": tasks}],
        }
        try:
            if self._plan_ts is None:
                resp = self._client.chat_postMessage(
                    thread_ts=self._thread_ts,
                    **payload,
                )
                self._plan_ts = str(resp["ts"])
            else:
                self._client.chat_update(ts=self._plan_ts, **payload)
        except Exception:
            logger.warning(
                "dynamic_workflow_plan_block_failed",
                workflow_channel=self._channel_id,
            )

    def _set_status(self, status: str) -> None:
        truncated = status[:_MAX_STATUS_LENGTH]
        try:
            setter = getattr(self._client, "assistant_threads_setStatus", None)
            if setter is not None:
                setter(
                    channel_id=self._channel_id,
                    thread_ts=self._thread_ts,
                    status=truncated,
                )
                return
            api_call = getattr(self._client, "api_call", None)
            if api_call is None:
                return
            api_call(
                api_method="assistant.threads.setStatus",
                json={
                    "status": truncated,
                    "channel_id": self._channel_id,
                    "thread_ts": self._thread_ts,
                    "loading_messages": [truncated or "finalizing response..."],
                },
            )
        except Exception:
            logger.debug("dynamic_workflow_status_failed")


def _task(item: Any) -> dict[str, Any]:
    title = item.node_id
    if item.agent_id:
        title = f"{item.node_id} · {item.agent_id}"
    task: dict[str, Any] = {
        "task_id": item.node_id,
        "title": title,
        "status": _SLACK_STATUS.get(item.status, "pending"),
    }
    if item.error_category:
        task["details"] = {
            "type": "rich_text",
            "elements": [
                {
                    "type": "rich_text_section",
                    "elements": [{"type": "text", "text": item.error_category}],
                }
            ],
        }
    return task


def _title(progress: WorkflowProgress) -> str:
    done = sum(
        1
        for item in progress.node_states
        if item.status in {NodeStatus.SUCCEEDED, NodeStatus.FAILED, NodeStatus.BLOCKED}
    )
    total = len(progress.node_states)
    if done >= total:
        return "Workflow complete"
    return f"Workflow {done}/{total}"


def _status_text(progress: WorkflowProgress) -> str:
    running = [
        item.node_id
        for item in progress.node_states
        if item.status is NodeStatus.RUNNING
    ]
    done = sum(
        1
        for item in progress.node_states
        if item.status in {NodeStatus.SUCCEEDED, NodeStatus.FAILED, NodeStatus.BLOCKED}
    )
    total = len(progress.node_states)
    if not running:
        return "" if done >= total else f"Workflow {done}/{total}"
    label = running[0]
    if len(running) > 1:
        label = f"{label} +{len(running) - 1}"
    return f"Running {label} ({done}/{total})"
