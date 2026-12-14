# Re-export from shared location — single source of truth.
from pydantic import BaseModel, Field

from src.agents.schemas import AgentPrompt as AgentPrompt  # noqa: F401


class WorkflowDefinition(BaseModel):
    """A single supported workflow entry from workflows.yaml."""

    name: str
    description: str
    repo: str
    workflow_id: str
    ref: str = "master"
    trigger_phrases: list[str] = Field(default_factory=list)
    additional_instructions: str | None = None


class WorkflowRegistry(BaseModel):
    """The full workflows.yaml content."""

    workflows: list[WorkflowDefinition]
