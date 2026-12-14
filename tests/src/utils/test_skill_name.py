"""Tests for the shared skill-name path-traversal guard."""

import pytest

from src.utils.skill_name import is_safe_skill_name


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("critical-journeys", True),
        ("web-discovery", True),
        ("a1b2", True),
        ("mobile-app/mobile-app-signup", True),
        ("web-app/web-signup", True),
        ("a/b/c", True),
        ("", False),
        ("../traversal", False),
        ("foo/../bar", False),
        ("/absolute", False),
        ("foo//bar", False),
        ("foo/", False),
        ("/foo", False),
        ("UPPER", False),
        ("has space", False),
        ("double--dash", False),
        ("-leading-dash", False),
        ("trailing-dash-", False),
        ("nested/-bad", False),
    ],
)
def test_is_safe_skill_name(name: str, expected: bool) -> None:
    """Skill names sourced from settings must reject path-traversal payloads."""
    assert is_safe_skill_name(name) is expected  # nosec
