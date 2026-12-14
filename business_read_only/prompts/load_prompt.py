"""Load prompt configuration for the read-only business rules agent."""

from pathlib import Path

import yaml

from src.agents.schemas import AgentPrompt
from src.logging import get_logger

logger = get_logger(__name__)


def load_business_rules_agent_prompt(file_path: Path) -> AgentPrompt:
    """Load agent prompt from YAML file.

    Args:
        file_path: Path to the YAML prompt file

    Returns:
        AgentPrompt instance

    """
    with open(file_path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return AgentPrompt(**data)
