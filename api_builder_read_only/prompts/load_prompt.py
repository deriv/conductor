"""Prompt loader for API Builder Read-Only Agent."""

from pathlib import Path

import yaml

from src.agents.schemas import AgentPrompt


def load_buildship_agent_prompt(prompt_file: Path) -> AgentPrompt:
    """Load BuildShip agent prompt from YAML file.

    Args:
        prompt_file: Path to the prompt YAML file

    Returns:
        AgentPrompt instance with loaded configuration

    """
    with open(prompt_file, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    return AgentPrompt(
        agent_name=data["agent_name"],
        agent_description=data["agent_description"],
        agent_instruction=data["agent_instruction"],
    )
