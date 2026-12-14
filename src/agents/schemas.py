"""Shared Pydantic schemas for agent prompt configuration."""

from pydantic import BaseModel, Field


class AgentPrompt(BaseModel):
    """Schema for agent prompt configuration.

    Attributes:
        agent_name: The name identifier for the agent
        agent_description: A brief description of the agent's purpose
        agent_instruction: Detailed instructions for the agent's behavior

    """

    agent_name: str = Field(
        ..., min_length=1, description="The name identifier for the agent"
    )
    agent_description: str = Field(
        ...,
        min_length=1,
        description="A brief description of the agent's purpose and capabilities",
    )
    agent_instruction: str = Field(
        ...,
        min_length=1,
        description="Detailed instructions defining the agent's behavior and guidelines",
    )
