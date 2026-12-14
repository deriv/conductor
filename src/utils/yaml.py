"""Shared YAML loading utilities."""

from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]


def load_yaml(file_path: Path) -> Any:
    """Load a YAML file and return its parsed contents."""
    if not file_path.exists():
        raise FileNotFoundError(f"YAML file not found: {file_path}")

    with open(file_path, encoding="utf-8") as f:
        return yaml.safe_load(f)
