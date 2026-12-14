"""Tests for authorization data security utilities."""

import time
from unittest.mock import patch

import pytest

from slack_app.auth_security import (
    AuthDataExpiredError,
    AuthDataTamperedError,
    sign_auth_data,
    validate_auth_data,
)


@pytest.fixture
def auth_data():
    """Fixture providing sample authorization data."""
    return {
        "allowed_agents": ["business_rules", "slack_orchestrator"],
        "user_email": "test@example.com",
        "access_level": "write",
    }


@pytest.fixture
def mock_secret_key():
    """Fixture to mock the secret key setting."""
    with patch("slack_app.auth_security.settings") as mock_settings:
        mock_settings.SLACK_AUTH_SECRET_KEY = "a" * 64  # 64-char hex string
        mock_settings.SLACK_AUTH_DATA_TTL = 300
        yield mock_settings


class TestSignAuthData:
    """Tests for sign_auth_data function."""

    def test_sign_auth_data_success(self, auth_data, mock_secret_key) -> None:
        """Test successful signing of auth data."""
        signed_data = sign_auth_data(auth_data)

        # Check that required fields are present
        assert "allowed_agents" in signed_data  # nosec
        assert "user_email" in signed_data  # nosec
        assert "access_level" in signed_data  # nosec
        assert "timestamp" in signed_data  # nosec
        assert "nonce" in signed_data  # nosec
        assert "signature" in signed_data  # nosec

        # Check that original data is preserved
        assert signed_data["allowed_agents"] == auth_data["allowed_agents"]  # nosec
        assert signed_data["user_email"] == auth_data["user_email"]  # nosec
        assert signed_data["access_level"] == auth_data["access_level"]  # nosec

        # Check that timestamp is reasonable (within last second)
        assert abs(signed_data["timestamp"] - int(time.time())) <= 1  # nosec

        # Check that nonce is 32 characters (16 bytes hex-encoded)
        assert len(signed_data["nonce"]) == 32  # nosec

        # Check that signature is 64 characters (SHA256 hex-encoded)
        assert len(signed_data["signature"]) == 64  # nosec

    def test_sign_auth_data_missing_field(self, mock_secret_key) -> None:
        """Test signing auth data with missing required field."""
        incomplete_data = {
            "user_email": "test@example.com",
            "access_level": "write",
            # Missing allowed_agents
        }

        with pytest.raises(ValueError, match="Missing required fields"):
            sign_auth_data(incomplete_data)

    def test_sign_auth_data_no_secret_key(self, auth_data) -> None:
        """Test signing auth data without secret key configured."""
        with patch("slack_app.auth_security.settings") as mock_settings:
            mock_settings.SLACK_AUTH_SECRET_KEY = ""  # nosec

            with pytest.raises(
                ValueError, match="SLACK_AUTH_SECRET_KEY must be configured"
            ):
                sign_auth_data(auth_data)

    def test_sign_auth_data_deterministic_with_same_timestamp_nonce(
        self, auth_data, mock_secret_key
    ) -> None:
        """Test that signing is deterministic with same timestamp and nonce."""
        # Mock time and secrets to get deterministic results
        with patch("slack_app.auth_security.time.time", return_value=1234567890):
            with patch(
                "slack_app.auth_security.secrets.token_hex", return_value="0" * 32
            ):
                signed_data_1 = sign_auth_data(auth_data)
                signed_data_2 = sign_auth_data(auth_data)

                # Signatures should be identical with same inputs
                assert signed_data_1["signature"] == signed_data_2["signature"]  # nosec


class TestValidateAuthData:
    """Tests for validate_auth_data function."""

    def test_validate_auth_data_success(self, auth_data, mock_secret_key) -> None:
        """Test successful validation of signed auth data."""
        signed_data = sign_auth_data(auth_data)
        validated_data = validate_auth_data(signed_data)

        # Check that original data is returned (without signature metadata)
        assert validated_data == auth_data  # nosec
        assert "timestamp" not in validated_data  # nosec
        assert "nonce" not in validated_data  # nosec
        assert "signature" not in validated_data  # nosec

    def test_validate_auth_data_expired(self, auth_data, mock_secret_key) -> None:
        """Test validation of expired auth data."""
        # Create signed data with old timestamp
        with patch("slack_app.auth_security.time.time", return_value=1234567890):
            signed_data = sign_auth_data(auth_data)

        # Validate with current time (data is now old)
        with patch(
            "slack_app.auth_security.time.time", return_value=1234567890 + 301
        ):  # 301 seconds later (> TTL)
            with pytest.raises(AuthDataExpiredError, match="Authorization expired"):
                validate_auth_data(signed_data)

    def test_validate_auth_data_future_timestamp(
        self, auth_data, mock_secret_key
    ) -> None:
        """Test validation of auth data with timestamp in the future."""
        # Create signed data with future timestamp
        with patch("slack_app.auth_security.time.time", return_value=1234567890 + 100):
            signed_data = sign_auth_data(auth_data)

        # Validate with earlier time
        with patch("slack_app.auth_security.time.time", return_value=1234567890):
            with pytest.raises(
                AuthDataTamperedError, match="Authorization data is invalid"
            ):
                validate_auth_data(signed_data)

    def test_validate_auth_data_invalid_signature(
        self, auth_data, mock_secret_key
    ) -> None:
        """Test validation of auth data with tampered signature."""
        signed_data = sign_auth_data(auth_data)

        # Tamper with the signature
        signed_data["signature"] = "0" * 64

        with pytest.raises(AuthDataTamperedError, match="signature is invalid"):
            validate_auth_data(signed_data)

    def test_validate_auth_data_tampered_content(
        self, auth_data, mock_secret_key
    ) -> None:
        """Test validation of auth data with tampered content."""
        signed_data = sign_auth_data(auth_data)

        # Tamper with the allowed_agents
        signed_data["allowed_agents"].append("unauthorized_agent")

        with pytest.raises(AuthDataTamperedError, match="signature is invalid"):
            validate_auth_data(signed_data)

    def test_validate_auth_data_missing_field(self, mock_secret_key) -> None:
        """Test validation of auth data with missing required field."""
        incomplete_data = {
            "allowed_agents": ["business_rules"],
            "user_email": "test@example.com",
            "access_level": "write",
            "timestamp": int(time.time()),
            "nonce": "0" * 32,
            # Missing signature
        }

        with pytest.raises(ValueError, match="Missing required fields"):
            validate_auth_data(incomplete_data)

    def test_validate_auth_data_no_secret_key(self, auth_data) -> None:
        """Test validation without secret key configured."""
        # Sign with a key
        with patch("slack_app.auth_security.settings") as mock_settings:
            mock_settings.SLACK_AUTH_SECRET_KEY = "a" * 64
            mock_settings.SLACK_AUTH_DATA_TTL = 300
            signed_data = sign_auth_data(auth_data)

        # Try to validate without key
        with patch("slack_app.auth_security.settings") as mock_settings:
            mock_settings.SLACK_AUTH_SECRET_KEY = ""  # nosec

            with pytest.raises(
                ValueError, match="SLACK_AUTH_SECRET_KEY must be configured"
            ):
                validate_auth_data(signed_data)

    def test_validate_auth_data_different_secret_key(self, auth_data) -> None:
        """Test validation with different secret key fails."""
        # Sign with one key
        with patch("slack_app.auth_security.settings") as mock_settings:
            mock_settings.SLACK_AUTH_SECRET_KEY = "a" * 64
            mock_settings.SLACK_AUTH_DATA_TTL = 300
            signed_data = sign_auth_data(auth_data)

        # Try to validate with different key
        with patch("slack_app.auth_security.settings") as mock_settings:
            mock_settings.SLACK_AUTH_SECRET_KEY = "b" * 64
            mock_settings.SLACK_AUTH_DATA_TTL = 300

            with pytest.raises(AuthDataTamperedError, match="signature is invalid"):
                validate_auth_data(signed_data)

    def test_validate_auth_data_within_ttl(self, auth_data, mock_secret_key) -> None:
        """Test validation of auth data within TTL passes."""
        # Create signed data
        with patch("slack_app.auth_security.time.time", return_value=1234567890):
            signed_data = sign_auth_data(auth_data)

        # Validate 299 seconds later (< TTL of 300)
        with patch("slack_app.auth_security.time.time", return_value=1234567890 + 299):
            validated_data = validate_auth_data(signed_data)
            assert validated_data == auth_data  # nosec


class TestEndToEnd:
    """End-to-end tests for sign and validate workflow."""

    def test_full_workflow(self, auth_data, mock_secret_key) -> None:
        """Test complete sign -> validate workflow."""
        # Sign the data
        signed_data = sign_auth_data(auth_data)

        # Simulate passing to another thread (short delay)
        time.sleep(0.1)

        # Validate the data
        validated_data = validate_auth_data(signed_data)

        # Check that we got back the original data
        assert validated_data == auth_data  # nosec

    def test_workflow_with_different_auth_levels(self, mock_secret_key) -> None:
        """Test workflow with different access levels."""
        test_cases = [
            {
                "allowed_agents": ["business_rules", "security_reviewer"],
                "user_email": "admin@example.com",
                "access_level": "write",
            },
            {
                "allowed_agents": ["business_read_only"],
                "user_email": "user@example.com",
                "access_level": "read",
            },
            {
                "allowed_agents": [],
                "user_email": "restricted@example.com",
                "access_level": "none",
            },
        ]

        for test_data in test_cases:
            signed_data = sign_auth_data(test_data)
            validated_data = validate_auth_data(signed_data)
            assert validated_data == test_data  # nosec
