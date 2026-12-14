"""Module for loading and validating the Slack research agent prompt."""

from pathlib import Path

from src.agents.prompt_loader import load_agent_prompt
from src.agents.schemas import AgentPrompt


def load_slack_research_agent_prompt(file_path: Path) -> AgentPrompt:
    """Load and validate the agent prompt from a YAML file."""
    return load_agent_prompt(file_path)
