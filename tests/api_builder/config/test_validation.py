"""Tests for the ADK URL security validation."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from _pytest.monkeypatch import MonkeyPatch

from api_builder.config.validation import validate_adk_url_security


@pytest.fixture
def mock_logger() -> Generator[MagicMock]:
    """Fixture to mock the logger."""
    with patch("api_builder.config.validation.get_logger") as mock_get_logger:
        mock_log = MagicMock()
        mock_get_logger.return_value = mock_log
        yield mock_log


def test_validate_adk_url_security_no_url(
    mock_logger: MagicMock,
    monkeypatch: MonkeyPatch,
) -> None:
    """Test that no log is produced when ADK_BASE_URL is not set."""
    monkeypatch.delenv("ADK_BASE_URL", raising=False)
    with patch("api_builder.config.validation.settings") as mock_settings:
        mock_settings.ADK_BASE_URL = ""
        validate_adk_url_security()
    mock_logger.info.assert_not_called()
    mock_logger.warning.assert_not_called()
    mock_logger.error.assert_not_called()
    mock_logger.critical.assert_not_called()


def test_validate_adk_url_security_https(
    mock_logger: MagicMock,
    monkeypatch: MonkeyPatch,
) -> None:
    """Test that an info log is produced for HTTPS URLs."""
    with patch("api_builder.config.validation.settings") as mock_settings:
        mock_settings.ADK_BASE_URL = "https://secure.example.com"
        validate_adk_url_security()
        mock_logger.info.assert_called_with(
            "adk_base_url_is_using_https", adk_url="https://secure.example.com"
        )


@pytest.mark.parametrize(
    "local_url",
    [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://0.0.0.0:8000",
        "http://adk-server:8000",
        "http://service.local",
        "http://service.internal",
        "http://10.0.0.1",
        "http://172.16.0.1",
        "http://192.168.1.1",
    ],
)
def test_validate_adk_url_security_http_local(
    mock_logger: MagicMock, monkeypatch: MonkeyPatch, local_url: str
) -> None:
    """Test that a debug log is produced for local HTTP URLs."""
    with patch("api_builder.config.validation.settings") as mock_settings:
        mock_settings.ADK_BASE_URL = local_url
        mock_settings.ENVIRONMENT = "development"
        validate_adk_url_security()
        mock_logger.debug.assert_called_with(
            "adk_base_url_is_using_http_for_local_deployment", adk_url=local_url
        )


def test_validate_adk_url_security_http_non_local(
    mock_logger: MagicMock, monkeypatch: MonkeyPatch
) -> None:
    """Test that an error log is produced for non-local HTTP URLs."""
    with patch("api_builder.config.validation.settings") as mock_settings:
        mock_settings.ADK_BASE_URL = "http://insecure.example.com"
        mock_settings.ENVIRONMENT = "development"
        validate_adk_url_security()
        mock_logger.error.assert_called_with(
            "SECURITY WARNING: ADK_BASE_URL is using HTTP for non-local deployment! "
            "URL: http://insecure.example.com. This is a security risk. Please use HTTPS."
        )


@pytest.mark.parametrize("prod_env", ["production", "prod", "staging"])
def test_validate_adk_url_security_http_production(
    mock_logger: MagicMock, monkeypatch: MonkeyPatch, prod_env: str
) -> None:
    """Test that a critical log is produced for HTTP in production environments."""
    with patch("api_builder.config.validation.settings") as mock_settings:
        mock_settings.ADK_BASE_URL = "http://insecure.example.com"
        mock_settings.ENVIRONMENT = prod_env
        validate_adk_url_security()
        mock_logger.critical.assert_called_with(
            f"CRITICAL: HTTP is being used in {prod_env} environment! "
            "This exposes sensitive data. HTTPS is required for production deployments."
        )


def test_validate_adk_url_security_unexpected_protocol(
    mock_logger: MagicMock, monkeypatch: MonkeyPatch
) -> None:
    """Test that a warning log is produced for unexpected protocols."""
    with patch("api_builder.config.validation.settings") as mock_settings:
        mock_settings.ADK_BASE_URL = "ftp://insecure.example.com"
        validate_adk_url_security()
        mock_logger.warning.assert_called_with(
            "adk_base_url_has_unexpected_protocol", adk_url="ftp://insecure.example.com"
        )
