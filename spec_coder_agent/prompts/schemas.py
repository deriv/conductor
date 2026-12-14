from pydantic import BaseModel


class AgentPrompt(BaseModel):
    """Prompt schema for the spec-based coder agent."""

    agent_name: str
    agent_description: str
    agent_instruction: str
