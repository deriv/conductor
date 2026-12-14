"""Load Modify PR agent prompt YAML."""

from pathlib import Path

from src.utils.yaml import load_yaml

from .schemas import AgentPrompt


def load_modify_pr_agent_prompt(file_path: Path) -> AgentPrompt:
    """Load and validate the agent prompt from YAML."""
    return AgentPrompt(**load_yaml(file_path))
