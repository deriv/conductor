"""Shared prompt loading utility for all standard agents."""

from pathlib import Path

from src.utils.yaml import load_yaml

from .schemas import AgentPrompt


def load_agent_prompt(file_path: Path) -> AgentPrompt:
    """Load and validate an agent prompt from a YAML file.

    Args:
        file_path: Path to the YAML prompt file.

    Returns:
        AgentPrompt instance with loaded configuration.

    Raises:
        FileNotFoundError: If the YAML file does not exist.
        ValidationError: If the YAML data does not match the AgentPrompt schema.

    """
    data = load_yaml(file_path)
    return AgentPrompt(**data)
