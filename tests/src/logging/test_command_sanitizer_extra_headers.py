"""Lighthouse --extra-headers must not leak CF Access tokens into logs."""

from src.logging.sanitizer import sanitize_command_for_logging


def test_extra_headers_json_is_redacted() -> None:
    command = [
        "lighthouse",
        "https://preview.example.com",
        "--extra-headers",
        '{"CF-Access-Client-Secret":"csecret"}',
    ]
    sanitized = sanitize_command_for_logging(command)
    assert "csecret" not in sanitized  # nosec
    assert "--extra-headers [REDACTED]" in sanitized  # nosec


def test_extra_headers_equals_form_is_redacted() -> None:
    command = [
        "lhci",
        "autorun",
        '--extra-headers={"CF-Access-Client-Secret":"csecret"}',
    ]
    sanitized = sanitize_command_for_logging(command)
    assert "csecret" not in sanitized  # nosec
    assert "--extra-headers=[REDACTED]" in sanitized  # nosec
