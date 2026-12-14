from pydantic import BaseModel


class AgentPrompt(BaseModel):
    """Prompt schema for the Modify PR agent."""

    agent_name: str
    agent_description: str
    agent_instruction: str
