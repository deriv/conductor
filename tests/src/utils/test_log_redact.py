"""Tests for log redaction helpers."""

from __future__ import annotations

from src.utils.log_redact import redact_credential_text, redact_tool_args

_SENSITIVE = frozenset(
    ["value", "password", "token", "secret", "api_key", "authorization", "auth", "key"]
)


def test_redact_credential_text_masks_testmu_yml_lines() -> None:
    content = (
        "userName: bs-user\naccessKey: bs-secret-key\nprojectName: your-app-layout\n"
    )
    redacted = redact_credential_text(content)
    assert "bs-user" not in redacted  # nosec
    assert "bs-secret-key" not in redacted  # nosec
    assert "userName: <redacted>" in redacted  # nosec
    assert "accessKey: <redacted>" in redacted  # nosec
    assert "projectName: your-app-layout" in redacted  # nosec


def test_redact_tool_args_masks_write_file_content() -> None:
    redacted = redact_tool_args(
        {
            "file_path": "/tmp/testmu.yml",
            "content": "userName: alice\naccessKey: super-secret\n",
        },
        sensitive_keys=_SENSITIVE,
    )
    assert "super-secret" not in redacted["content"]  # nosec
    assert "accessKey: <redacted>" in redacted["content"]  # nosec
    assert redacted["file_path"] == "/tmp/testmu.yml"  # nosec


def test_redact_credential_text_masks_sdk_user_and_accesskey_lines() -> None:
    """``user:`` is the TestMu SDK key; it must redact like leftover userName."""
    content = (
        "user: ${LT_USERNAME}\n"
        "accessKey: ${LT_ACCESS_KEY}\n"
        "projectName: your-app-layout\n"
        "user: literal-username\n"
    )
    redacted = redact_credential_text(content)
    assert "${LT_USERNAME}" not in redacted  # nosec
    assert "${LT_ACCESS_KEY}" not in redacted  # nosec
    assert "literal-username" not in redacted  # nosec
    assert "user: <redacted>" in redacted  # nosec
    assert "accessKey: <redacted>" in redacted  # nosec
    assert "projectName: your-app-layout" in redacted  # nosec
