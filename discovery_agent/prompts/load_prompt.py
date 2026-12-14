"""Module for loading and validating Web Quality Automation Engineer prompts from YAML files."""

from pathlib import Path

from src.agents.prompt_loader import load_agent_prompt
from src.agents.schemas import AgentPrompt


def load_discovery_agent_prompt(file_path: Path) -> AgentPrompt:
    """Load and validate the agent prompt from a YAML file."""
    return load_agent_prompt(file_path)
