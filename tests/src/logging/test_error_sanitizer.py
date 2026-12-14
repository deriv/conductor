"""Tests for sanitize_error_for_logging (CWE-532 credential redaction)."""

from src.logging.sanitizer import sanitize_error_for_logging


def test_redacts_bare_anthropic_style_key() -> None:
    secret = "sk-ant-" + "x" * 24
    out = sanitize_error_for_logging(ValueError(f"Invalid API key: {secret}"))
    assert secret not in out
    assert "[REDACTED]" in out


def test_redacts_bare_openai_style_key() -> None:
    secret = "sk-" + "y" * 30
    out = sanitize_error_for_logging(RuntimeError(f"auth failed for {secret}"))
    assert secret not in out


def test_redacts_bearer_token_via_base_sanitizer() -> None:
    out = sanitize_error_for_logging(ValueError("401: Bearer abc.def.ghi"))
    assert "abc.def.ghi" not in out


def test_truncates_long_messages() -> None:
    out = sanitize_error_for_logging(ValueError("e" * 1000), max_length=100)
    assert len(out) == 100


def test_short_non_sensitive_message_unchanged() -> None:
    out = sanitize_error_for_logging(ValueError("boom"))
    assert out == "boom"
