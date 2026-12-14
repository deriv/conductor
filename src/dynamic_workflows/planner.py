"""Structured planner that emits a validated, immutable workflow DAG."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from google.adk.agents import Agent
from pydantic import ValidationError

from src.agents.factory import switchable_anthropic_agent_model_config
from src.config.agent_registry import AgentInfo
from src.config.settings import settings
from src.dynamic_workflows.models import (
    PlannerCatalogEntry,
    PolicyIssue,
    WorkflowPlan,
)
from src.dynamic_workflows.policy import PolicyLimits, validate_plan

ProposePlan = Callable[
    [str, Sequence[PlannerCatalogEntry], list[PolicyIssue] | None],
    Awaitable[WorkflowPlan],
]


class PlanningError(Exception):
    """Raised when planning cannot produce an accepted immutable plan."""


_PROMPT_PATH = Path(__file__).with_name("planner_prompt.txt")


def load_planner_instruction() -> str:
    """Return the dedicated planner instruction."""
    return _PROMPT_PATH.read_text(encoding="utf-8")


def build_planner_agent() -> Agent:
    """Build a structured-output planner with no tools."""
    return Agent(
        name="dynamic_workflow_planner",
        model=switchable_anthropic_agent_model_config(
            model=settings.SLACK_ORCHESTRATOR_LLM_MODEL,
            temperature=0.0,
            extra_headers={},
        ).build(),
        description="Plans a constrained read-only DAG of authorized specialists.",
        instruction=load_planner_instruction(),
        output_schema=WorkflowPlan,
    )


async def plan_workflow(
    *,
    request: str,
    catalog: Sequence[PlannerCatalogEntry],
    agents: tuple[AgentInfo, ...],
    allowed_agents: Sequence[str] | str | None,
    workflow_allowlist: Sequence[str],
    limits: PolicyLimits,
    propose_plan: ProposePlan,
    max_attempts: int = 2,
) -> WorkflowPlan:
    """Validate planner output and allow at most one policy-guided correction."""
    feedback: list[PolicyIssue] | None = None
    last_error = "rejected"
    attempts = max(1, max_attempts)
    for _attempt in range(attempts):
        try:
            candidate = await propose_plan(request, catalog, feedback)
        except ValidationError as exc:
            raise PlanningError("malformed planner output") from exc
        result = validate_plan(
            candidate,
            allowed_agents=allowed_agents,
            workflow_allowlist=workflow_allowlist,
            limits=limits,
            agents=agents,
        )
        if result.accepted and result.plan is not None:
            return result.plan
        feedback = result.issues
        last_error = "rejected"
    raise PlanningError(last_error)
