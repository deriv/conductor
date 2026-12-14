"""Unit tests for loading API builder agent prompts."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from yaml import YAMLError  # Assuming load_yaml raises this on parse error

from api_builder.prompts.load_prompt import load_api_builder_agent_prompt

# --- Paths for Mocking ---
LOAD_YAML_PATH = "src.agents.prompt_loader.load_yaml"
AGENT_PROMPT_PATH = "src.agents.prompt_loader.AgentPrompt"


@pytest.fixture
def mock_path() -> Mock:
    """Provide a mock pathlib.Path object for tests."""
    return Mock(spec=Path, name="MockFilePath")


def test_load_api_builder_agent_prompt_success(
    monkeypatch: pytest.MonkeyPatch,
    mock_path: Mock,
) -> None:
    """Tests the happy path.

    - load_yaml returns valid data.
    - AgentPrompt successfully validates and creates an instance.
    """
    # Arrange
    # 1. Define the mock data that load_yaml will return
    mock_yaml_data = {
        "template": "This is a test prompt with {{variable}}.",
        "input_variables": ["variable"],
        "metadata": {"version": 1},
    }

    # 2. Define the mock instance that AgentPrompt will return
    mock_prompt_instance = Mock(name="MockAgentPromptInstance")

    # 3. Mock the dependencies
    mock_load_yaml = Mock(return_value=mock_yaml_data)
    monkeypatch.setattr(LOAD_YAML_PATH, mock_load_yaml)

    mock_agent_prompt = Mock(return_value=mock_prompt_instance)
    monkeypatch.setattr(AGENT_PROMPT_PATH, mock_agent_prompt)

    # Act
    result = load_api_builder_agent_prompt(mock_path)

    # Assert
    # 1. Check that load_yaml was called correctly
    mock_load_yaml.assert_called_once_with(mock_path)

    # 2. Check that AgentPrompt was instantiated with the data
    mock_agent_prompt.assert_called_once_with(**mock_yaml_data)

    # 3. Check that the function returned the created instance
    assert result is mock_prompt_instance  # nosec


def test_load_api_builder_agent_prompt_file_not_found(
    monkeypatch: pytest.MonkeyPatch,
    mock_path: Mock,
) -> None:
    """Tests that FileNotFoundError from load_yaml propagates up."""
    # Arrange
    # 1. Mock load_yaml to raise FileNotFoundError
    mock_load_yaml = Mock(side_effect=FileNotFoundError("File not found"))
    monkeypatch.setattr(LOAD_YAML_PATH, mock_load_yaml)

    # 2. Mock AgentPrompt (it should not be called)
    mock_agent_prompt = Mock()
    monkeypatch.setattr(AGENT_PROMPT_PATH, mock_agent_prompt)

    # Act & Assert
    with pytest.raises(FileNotFoundError):
        load_api_builder_agent_prompt(mock_path)

    # 1. Check that load_yaml was called
    mock_load_yaml.assert_called_once_with(mock_path)

    # 2. Check that AgentPrompt was *not* called, as the error happened before
    mock_agent_prompt.assert_not_called()


def test_load_api_builder_agent_prompt_invalid_yaml(
    monkeypatch: pytest.MonkeyPatch,
    mock_path: Mock,
) -> None:
    """Tests that a YAMLError from load_yaml propagates up."""
    # Arrange
    # 1. Mock load_yaml to raise YAMLError
    mock_load_yaml = Mock(side_effect=YAMLError("Invalid YAML syntax"))
    monkeypatch.setattr(LOAD_YAML_PATH, mock_load_yaml)

    # 2. Mock AgentPrompt (it should not be called)
    mock_agent_prompt = Mock()
    monkeypatch.setattr(AGENT_PROMPT_PATH, mock_agent_prompt)

    # Act & Assert
    with pytest.raises(YAMLError):
        load_api_builder_agent_prompt(mock_path)

    # 1. Check that load_yaml was called
    mock_load_yaml.assert_called_once_with(mock_path)

    # 2. Check that AgentPrompt was *not* called
    mock_agent_prompt.assert_not_called()


def test_load_api_builder_agent_prompt_schema_validation_error(
    monkeypatch: pytest.MonkeyPatch,
    mock_path: Mock,
) -> None:
    """Tests that a Pydantic ValidationError propagates up.

    This is for when the YAML data does not match the AgentPrompt schema.
    """
    # Arrange
    # 1. Define data that is valid YAML but *invalid* for the schema
    #    (e.g., missing a required 'template' field)
    mock_yaml_data = {
        "input_variables": ["variable"],
    }

    # 2. Create a realistic Pydantic error
    validation_error = ValidationError.from_exception_data(
        title="AgentPrompt",
        line_errors=[
            {
                "loc": ("template",),
                "type": "missing",
                "input": mock_yaml_data,  # <-- This key was missing
            }
        ],
    )

    # 3. Mock load_yaml to return the *invalid* data
    mock_load_yaml = Mock(return_value=mock_yaml_data)
    monkeypatch.setattr(LOAD_YAML_PATH, mock_load_yaml)

    # 4. Mock AgentPrompt to raise the validation error when called
    mock_agent_prompt = Mock(side_effect=validation_error)
    monkeypatch.setattr(AGENT_PROMPT_PATH, mock_agent_prompt)

    # Act & Assert
    with pytest.raises(ValidationError):
        load_api_builder_agent_prompt(mock_path)

    # 1. Check that load_yaml was called
    mock_load_yaml.assert_called_once_with(mock_path)

    # 2. Check that AgentPrompt *was* called with the invalid data
    mock_agent_prompt.assert_called_once_with(**mock_yaml_data)
