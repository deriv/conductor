"""Tests for the prompt loading functionality."""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pydantic import BaseModel, ValidationError

from business_rules.prompts.load_prompt import load_business_rules_agent_prompt

# --- Mocks & Fixtures ---


class MockAgentPromptSchema(BaseModel):
    """A mock Pydantic model to simulate the real AgentPrompt."""

    name: str
    instructions: str
    version: int


@pytest.fixture
def mock_path(tmp_path: Path) -> Path:
    """Create a dummy path object to use in tests."""
    return tmp_path / "dummy_prompt.yaml"


@pytest.fixture
def valid_yaml_data() -> dict[str, Any]:
    """Return a dictionary representing valid YAML data."""
    return {"name": "FinanceBot", "instructions": "Be helpful.", "version": 1}


# --- Tests ---


@patch("src.agents.prompt_loader.AgentPrompt", side_effect=MockAgentPromptSchema)
@patch("src.agents.prompt_loader.load_yaml")
def test_load_business_rules_agent_prompt_success(
    mock_load_yaml: MagicMock,
    mock_agent_prompt: MagicMock,
    mock_path: Path,
    valid_yaml_data: dict,
) -> None:
    """Test successful loading and validation of a prompt.

    1. load_yaml is called with the correct path.
    2. The YAML data is correctly parsed.
    3. The AgentPrompt model is instantiated with the data.
    """
    # Setup mock return value
    mock_load_yaml.return_value = valid_yaml_data

    # Execution
    result = load_business_rules_agent_prompt(mock_path)

    # Validation
    mock_load_yaml.assert_called_once_with(mock_path)
    assert isinstance(result, MockAgentPromptSchema)  # nosec
    assert result.name == "FinanceBot"  # nosec
    assert result.version == 1  # nosec


@patch("src.agents.prompt_loader.AgentPrompt", side_effect=MockAgentPromptSchema)
@patch("src.agents.prompt_loader.load_yaml")
def test_load_business_rules_agent_prompt_validation_error(
    mock_load_yaml: MagicMock, mock_agent_prompt: MagicMock, mock_path: Path
) -> None:
    """Test validation failure when a required field is missing."""
    # Setup mock to return incomplete data (missing 'version')
    invalid_data = {"name": "FinanceBot", "instructions": "Be helpful."}
    mock_load_yaml.return_value = invalid_data

    # Execution & Assertion
    with pytest.raises(ValidationError) as excinfo:
        load_business_rules_agent_prompt(mock_path)

    # specific check: ensure the error is about the missing field
    assert "version" in str(excinfo.value)  # nosec


@patch("src.agents.prompt_loader.load_yaml")
def test_load_business_rules_agent_prompt_file_not_found(
    mock_load_yaml: MagicMock, mock_path: Path
) -> None:
    """Test that a FileNotFoundError is propagated from the utility function."""
    # Setup mock to raise an exception
    mock_load_yaml.side_effect = FileNotFoundError("File not found")

    # Execution & Assertion
    with pytest.raises(FileNotFoundError):
        load_business_rules_agent_prompt(mock_path)


@patch("src.agents.prompt_loader.AgentPrompt", side_effect=MockAgentPromptSchema)
@patch("src.agents.prompt_loader.load_yaml")
def test_load_business_rules_agent_prompt_wrong_types(
    mock_load_yaml: MagicMock, mock_agent_prompt: MagicMock, mock_path: Path
) -> None:
    """Test validation failure when YAML data has incorrect types."""
    # Setup mock (version should be int, passing string "one")
    bad_type_data = {
        "name": "FinanceBot",
        "instructions": "Be helpful.",
        "version": "one",
    }
    mock_load_yaml.return_value = bad_type_data

    # Execution & Assertion
    with pytest.raises(ValidationError) as excinfo:
        load_business_rules_agent_prompt(mock_path)

    # Updated assertion to match Pydantic V2 error message
    assert "Input should be a valid integer" in str(excinfo.value)  # nosec
