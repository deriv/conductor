"""Pydantic models for the cron scheduler (Supabase-backed) and run results."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class ScheduleKind(StrEnum):
    """Supported schedule types."""

    cron = "cron"


class CronSchedule(BaseModel):
    """Cron-based schedule definition."""

    kind: Literal["cron"] = "cron"
    expr: str = Field(..., description="Standard 5-field cron expression")
    tz: str = Field(default="UTC", description="IANA timezone name")


class SessionTarget(StrEnum):
    """How the job's ADK session is managed per run."""

    isolated = "isolated"
    existing = "existing"


class WakeMode(StrEnum):
    """Behaviour when the scheduler starts and nextRunAtMs is in the past."""

    now = "now"
    skip = "skip"


class AgentTurnPayload(BaseModel):
    """Payload for an agentTurn job — fires a chat message to an agent."""

    kind: Literal["agentTurn"] = "agentTurn"
    message: str = Field(..., description="Message to send to the agent")
    timeout_seconds: int = Field(
        default=300,
        alias="timeoutSeconds",
        description="Maximum seconds to wait for agent response",
    )

    model_config = {"populate_by_name": True}


class DeliveryChannel(StrEnum):
    """Delivery channels for run-result notifications."""

    slack = "slack"
    none = "none"


class DeliveryMode(StrEnum):
    """How to deliver the run result."""

    announce = "announce"
    direct = "direct"
    silent = "silent"


class DeliveryConfig(BaseModel):
    """Where/how to deliver run results or notifications."""

    mode: DeliveryMode = DeliveryMode.silent
    channel: DeliveryChannel = DeliveryChannel.none
    to: str | None = Field(default=None, description="Slack channel ID or user ID")


class JobState(BaseModel):
    """Mutable runtime state of a job, updated after each run."""

    next_run_at_ms: int | None = Field(default=None, alias="nextRunAtMs")
    last_run_at_ms: int | None = Field(default=None, alias="lastRunAtMs")
    last_status: str | None = Field(default=None, alias="lastStatus")
    last_duration_ms: int | None = Field(default=None, alias="lastDurationMs")
    consecutive_errors: int = Field(default=0, alias="consecutiveErrors")

    model_config = {"populate_by_name": True}


class ActiveRunCheckpoint(BaseModel):
    """Identity of a cron run that is executing or was released for resume."""

    run_id: str = Field(alias="runId")
    session_id: str = Field(alias="sessionId")
    user_id: str = Field(alias="userId")
    status: Literal["running", "interrupted"] = "running"
    thread_ts: str | None = Field(default=None, alias="threadTs")
    stop_button_ts: str | None = Field(default=None, alias="stopButtonTs")
    plan_ts: str | None = Field(default=None, alias="planTs")
    stop_requested: bool = Field(default=False, alias="stopRequested")

    model_config = {"populate_by_name": True}


class PendingTrigger(BaseModel):
    """Dashboard/API request to fire a job outside its schedule."""

    requested_at_ms: int = Field(alias="requestedAtMs")
    requested_by: str | None = Field(default=None, alias="requestedBy")

    model_config = {"populate_by_name": True}


class CronJob(BaseModel):
    """A single scheduled job definition."""

    id: str = Field(..., description="UUID for this job")
    agent_id: str = Field(
        ..., alias="agentId", description="Agent identifier, e.g. 'discovery_agent'"
    )
    session_key: str | None = Field(
        default=None,
        alias="sessionKey",
        description="Session key reused when sessionTarget=existing",
    )
    name: str = Field(..., description="Human-readable job name")
    enabled: bool = Field(default=True)
    created_at_ms: int = Field(..., alias="createdAtMs")
    updated_at_ms: int = Field(..., alias="updatedAtMs")
    schedule: CronSchedule
    session_target: SessionTarget = Field(
        default=SessionTarget.isolated, alias="sessionTarget"
    )
    wake_mode: WakeMode = Field(default=WakeMode.skip, alias="wakeMode")
    payload: AgentTurnPayload
    delivery: DeliveryConfig = Field(default_factory=DeliveryConfig)
    state: JobState = Field(default_factory=JobState)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_by: str | None = Field(
        default=None,
        alias="createdBy",
        description="User ID or email of the creator",
    )
    updated_by: str | None = Field(
        default=None,
        alias="updatedBy",
        description="User ID or email of the last updater",
    )
    active_run: ActiveRunCheckpoint | None = Field(
        default=None,
        alias="activeRun",
        description="In-flight run checkpoint used to continue after a rolling deploy",
    )
    pending_trigger: PendingTrigger | None = Field(
        default=None,
        alias="pendingTrigger",
        description="Queued on-demand run; the scheduler claims and fires it",
    )

    model_config = {"populate_by_name": True}


class RunStatus(StrEnum):
    """Terminal status of a cron run."""

    ok = "ok"
    error = "error"
    timeout = "timeout"
