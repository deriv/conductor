"""Tests for API and AI security tools."""

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))


def test_schemathesis_schema_only_does_not_require_pentest_enabled(tmp_path):
    """Schema-only (dry-run) schemathesis must work without PENTEST_ENABLED."""
    schema = tmp_path / "openapi.yaml"
    schema.write_text("openapi: '3.0'\n")
    with patch("src.tools.api_security.validate_path", return_value=True):
        with patch(
            "src.tools.api_security._run_scanner", return_value="[schemathesis] ok"
        ) as mock_run:
            with patch("src.tools.api_security.settings") as mock_settings:
                mock_settings.PENTEST_ENABLED = False
                from src.tools.api_security import run_schemathesis

                result = run_schemathesis(str(schema))
    assert "disabled" not in result.lower()  # nosec — schema-only is always allowed


def test_schemathesis_live_endpoint_blocked_when_pentest_disabled(tmp_path):
    """Live-endpoint schemathesis must be blocked when PENTEST_ENABLED=false."""
    schema = tmp_path / "openapi.yaml"
    schema.write_text("openapi: '3.0'\n")
    with patch("src.tools.api_security.settings") as mock_settings:
        mock_settings.PENTEST_ENABLED = False
        mock_settings.PENTEST_ALLOWED_TARGETS = []
        from src.tools.api_security import run_schemathesis

        result = run_schemathesis(str(schema), base_url="https://api.example.com")
    assert "disabled" in result.lower()  # nosec


def test_schemathesis_live_endpoint_blocked_when_target_not_allowlisted(tmp_path):
    """Live-endpoint schemathesis must be blocked when target is not allowlisted."""
    schema = tmp_path / "openapi.yaml"
    schema.write_text("openapi: '3.0'\n")
    with patch("src.tools.api_security.settings") as mock_settings:
        mock_settings.PENTEST_ENABLED = True
        mock_settings.PENTEST_ALLOWED_TARGETS = ["https://allowed.example.com"]
        from src.tools.api_security import run_schemathesis

        result = run_schemathesis(str(schema), base_url="https://evil.example.com")
    assert "not in PENTEST_ALLOWED_TARGETS" in result  # nosec


def test_garak_remote_provider_blocked_when_pentest_disabled():
    """garak against a remote provider must be blocked when PENTEST_ENABLED=false."""
    with patch("src.tools.api_security.settings") as mock_settings:
        mock_settings.PENTEST_ENABLED = False
        mock_settings.PENTEST_ALLOWED_TARGETS = []
        from src.tools.api_security import run_garak

        result = run_garak("openai:gpt-4")
    assert "disabled" in result.lower()  # nosec


def test_garak_function_tool_declaration_builds() -> None:
    """ADK must be able to build a FunctionTool schema for run_garak.

    A param named ``model_config`` collides with pydantic create_model and
    crashes security-review with ``PydanticUndefinedType object is not iterable``.
    """
    from google.adk.tools.function_tool import FunctionTool

    from src.tools.api_security import run_garak

    declaration = FunctionTool(run_garak)._get_declaration()
    assert declaration is not None  # nosec
    assert declaration.name == "run_garak"  # nosec
    schema = declaration.parameters_json_schema or {}
    properties = schema.get("properties") or {}
    assert "model_descriptor" in properties  # nosec
    assert "model_config" not in properties  # nosec
