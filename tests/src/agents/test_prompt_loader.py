"""Tests for the shared load_agent_prompt utility in src/agents/prompt_loader.py."""

from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from src.agents.prompt_loader import load_agent_prompt
from src.agents.schemas import AgentPrompt

VALID_YAML_DATA = {
    "agent_name": "test_agent",
    "agent_description": "A test agent.",
    "agent_instruction": "Do the thing.",
}


def test_load_agent_prompt_returns_agent_prompt() -> None:
    """load_agent_prompt returns a populated AgentPrompt on success."""
    with patch("src.agents.prompt_loader.load_yaml", return_value=VALID_YAML_DATA):
        result = load_agent_prompt(Path("fake.yaml"))

    assert isinstance(result, AgentPrompt)  # nosec
    assert result.agent_name == "test_agent"  # nosec
    assert result.agent_description == "A test agent."  # nosec
    assert result.agent_instruction == "Do the thing."  # nosec


def test_load_agent_prompt_raises_on_missing_field() -> None:
    """load_agent_prompt raises ValidationError when a required field is absent."""
    incomplete = {"agent_name": "test_agent"}

    with patch("src.agents.prompt_loader.load_yaml", return_value=incomplete):
        with pytest.raises(ValidationError):
            load_agent_prompt(Path("fake.yaml"))


def test_load_agent_prompt_propagates_file_not_found() -> None:
    """load_agent_prompt propagates FileNotFoundError from load_yaml."""
    with patch(
        "src.agents.prompt_loader.load_yaml",
        side_effect=FileNotFoundError("missing.yaml"),
    ):
        with pytest.raises(FileNotFoundError, match="missing.yaml"):
            load_agent_prompt(Path("missing.yaml"))


def test_load_agent_prompt_reads_real_yaml(tmp_path: Path) -> None:
    """load_agent_prompt parses a real YAML file correctly."""
    yaml_file = tmp_path / "prompt.yaml"
    yaml_file.write_text(
        "agent_name: real_agent\n"
        "agent_description: Real description.\n"
        "agent_instruction: Real instruction.\n",
        encoding="utf-8",
    )

    result = load_agent_prompt(yaml_file)

    assert result.agent_name == "real_agent"  # nosec
    assert result.agent_description == "Real description."  # nosec
    assert result.agent_instruction == "Real instruction."  # nosec


def test_per_agent_loaders_return_canonical_agent_prompt() -> None:
    """Per-agent loaders return instances of the shared AgentPrompt class."""
    repo_root = Path(__file__).resolve().parents[3]

    cases = [
        (
            "business_rules.prompts.load_prompt",
            "load_business_rules_agent_prompt",
            repo_root / "business_rules" / "prompts" / "agent_prompt.yaml",
        ),
        (
            "discovery_agent.prompts.load_prompt",
            "load_discovery_agent_prompt",
            repo_root / "discovery_agent" / "prompts" / "core.yaml",
        ),
        (
            "spec_agent.prompts.load_prompt",
            "load_spec_agent_prompt",
            repo_root / "spec_agent" / "prompts" / "agent_prompt.yaml",
        ),
    ]

    for module_path, func_name, yaml_path in cases:
        import importlib

        module = importlib.import_module(module_path)
        loader = getattr(module, func_name)
        result = loader(yaml_path)
        assert isinstance(result, AgentPrompt), (
            f"{func_name} did not return AgentPrompt"
        )  # nosec
        assert result.agent_name  # nosec
