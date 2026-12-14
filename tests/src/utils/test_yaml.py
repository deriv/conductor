"""Tests for the shared YAML loading utility."""

import sys
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.utils.yaml import load_yaml


class TestLoadYaml:
    """Tests for the `load_yaml` function."""

    def test_load_yaml_valid_content(self, tmp_path: Path) -> None:
        """Test that a valid YAML file is read and parsed correctly."""
        yaml_content = """
        database:
            host: localhost
            port: 5432
        users:
            - alice
            - bob
        """
        file_path = tmp_path / "config.yaml"
        file_path.write_text(yaml_content, encoding="utf-8")

        result = load_yaml(file_path)

        expected = {
            "database": {"host": "localhost", "port": 5432},
            "users": ["alice", "bob"],
        }
        assert result == expected  # nosec
        assert isinstance(result, dict)  # nosec

    def test_load_yaml_file_not_found(self) -> None:
        """Test that FileNotFoundError is raised when the file does not exist."""
        non_existent_path = Path("ghost_file.yaml")

        with pytest.raises(FileNotFoundError):
            load_yaml(non_existent_path)

    def test_load_yaml_invalid_syntax(self, tmp_path: Path) -> None:
        """Test that yaml.YAMLError is raised for invalid YAML."""
        bad_yaml = """
        key: value
          - indentation_error:
        """
        file_path = tmp_path / "bad.yaml"
        file_path.write_text(bad_yaml, encoding="utf-8")

        with pytest.raises(yaml.YAMLError):
            load_yaml(file_path)

    def test_load_yaml_empty_file(self, tmp_path: Path) -> None:
        """Test behavior when the YAML file is empty."""
        file_path = tmp_path / "empty.yaml"
        file_path.write_text("", encoding="utf-8")

        result = load_yaml(file_path)

        assert result is None  # nosec

    def test_load_yaml_non_dict_root(self, tmp_path: Path) -> None:
        """Test behavior when the root YAML value is not a mapping."""
        yaml_content = "- item1\n- item2"
        file_path = tmp_path / "list.yaml"
        file_path.write_text(yaml_content, encoding="utf-8")

        result = load_yaml(file_path)

        assert result == ["item1", "item2"]  # nosec
        assert isinstance(result, list)  # nosec
