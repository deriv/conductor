"""Versioned contracts for constrained dynamic agent workflows."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class NodeStatus(StrEnum):
    """Terminal or in-progress status of one planned workflow node."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"


class PlannerCatalogEntry(BaseModel):
    """Routing metadata visible to the planner for one authorized agent."""

    model_config = ConfigDict(extra="forbid")

    agent_id: str
    display_name: str
    description: str
    capabilities: tuple[str, ...]
    routing_hint: str
    keywords: tuple[str, ...]
    auth_name: str
    read_only: bool


class WorkflowTaskNode(BaseModel):
    """One planner-authored specialist task in a DAG."""

    model_config = ConfigDict(extra="forbid")

    node_id: str
    agent_id: str
    task: str
    depends_on: list[str] = Field(default_factory=list)


class WorkflowPlan(BaseModel):
    """Schema-validated DAG returned by the planner."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str
    goal: str
    nodes: list[WorkflowTaskNode]


class PolicyIssue(BaseModel):
    """Machine-readable reason a plan or node was rejected."""

    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    node_id: str | None = None


class PolicyResult(BaseModel):
    """All-or-nothing outcome of deterministic plan validation."""

    model_config = ConfigDict(extra="forbid")

    accepted: bool
    issues: list[PolicyIssue] = Field(default_factory=list)
    plan: WorkflowPlan | None = None


class NodeResult(BaseModel):
    """Recorded outcome of one planned node."""

    model_config = ConfigDict(extra="forbid")

    node_id: str
    agent_id: str
    status: NodeStatus
    output: str | None = None
    error_category: str | None = None


class WorkflowResult(BaseModel):
    """Final or partial result of one dynamic workflow run."""

    model_config = ConfigDict(extra="forbid")

    workflow_id: str
    status: str
    node_results: list[NodeResult] = Field(default_factory=list)
    synthesis: str | None = None
