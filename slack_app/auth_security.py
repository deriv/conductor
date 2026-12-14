"""Security utilities for protecting authorization data from TOCTOU attacks.

This module provides functions to sign and validate authorization data that is
passed between threads, protecting against Time-of-Check-Time-of-Use (TOCTOU)
vulnerabilities.
"""

import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import OrderedDict
from typing import Any

from src.logging import get_logger

from .settings import settings

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Nonce replay-protection LRU
# Key: (user_email, nonce)  Value: expiry epoch (when it's safe to forget)
# We keep at most _NONCE_MAX_SIZE entries; on overflow the oldest is evicted.
# ---------------------------------------------------------------------------
_NONCE_MAX_SIZE = 10_000
_nonce_store: OrderedDict[tuple[str, str], float] = OrderedDict()
_nonce_lock = threading.Lock()


def _check_and_record_nonce(user_email: str, nonce: str, ttl: int) -> None:
    """Reject a nonce that has already been seen within its TTL window.

    Args:
        user_email: Identity that the nonce belongs to.
        nonce: The random nonce string from the signed payload.
        ttl: TTL in seconds; the nonce is tracked until ``now + ttl``.

    Raises:
        AuthDataTamperedError: If the nonce has already been used.

    """
    key = (user_email, nonce)
    now = time.time()
    with _nonce_lock:
        # Evict expired entries lazily (scan at most a small prefix)
        for k in list(_nonce_store.keys())[:100]:
            if _nonce_store[k] <= now:
                del _nonce_store[k]
            else:
                break

        if key in _nonce_store:
            raise AuthDataTamperedError("Authorization data has already been used")

        # Record and enforce capacity limit (evict oldest)
        _nonce_store[key] = now + ttl
        if len(_nonce_store) > _NONCE_MAX_SIZE:
            _nonce_store.popitem(last=False)


class AuthDataReplayError(Exception):
    """Exception raised when a nonce is reused within its TTL window."""


class AuthDataError(Exception):
    """Base exception for auth data validation errors."""

    pass


class AuthDataExpiredError(AuthDataError):
    """Exception raised when auth data has expired."""

    pass


class AuthDataTamperedError(AuthDataError):
    """Exception raised when auth data signature is invalid."""

    pass


def _get_secret_key() -> bytes:
    """Get the secret key for HMAC signing.

    Returns:
        Secret key as bytes

    Raises:
        ValueError: If SLACK_AUTH_SECRET_KEY is not configured

    """
    if not settings.SLACK_AUTH_SECRET_KEY:
        raise ValueError(
            "SLACK_AUTH_SECRET_KEY must be configured to use authorization data signing"
        )
    return settings.SLACK_AUTH_SECRET_KEY.encode("utf-8")


def _compute_signature(payload: str, secret_key: bytes) -> str:
    """Compute HMAC-SHA256 signature for a payload.

    Args:
        payload: The payload to sign
        secret_key: The secret key for signing

    Returns:
        Hex-encoded signature

    """
    return hmac.new(secret_key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def sign_auth_data(auth_data: dict[str, Any]) -> dict[str, Any]:
    """Sign authorization data with timestamp and HMAC signature.

    This function adds a timestamp and nonce to the auth data, then computes
    an HMAC signature to protect against tampering.

    Args:
        auth_data: The authorization data to sign (must contain allowed_agents,
                   user_email, and access_level)

    Returns:
        Signed auth data with added fields: timestamp, nonce, and signature

    Raises:
        ValueError: If required fields are missing or secret key is not configured

    """
    # Validate required fields
    required_fields = ["allowed_agents", "user_email", "access_level"]
    missing_fields = [field for field in required_fields if field not in auth_data]
    if missing_fields:
        raise ValueError(f"Missing required fields: {', '.join(missing_fields)}")

    # Get secret key
    secret_key = _get_secret_key()

    # Add timestamp and nonce
    timestamp = int(time.time())
    nonce = secrets.token_hex(16)

    # Create a copy to avoid modifying the original
    signed_data = auth_data.copy()
    signed_data["timestamp"] = timestamp
    signed_data["nonce"] = nonce

    # Create canonical payload for signing (sorted keys for consistency)
    payload_dict = {
        "allowed_agents": signed_data["allowed_agents"],
        "user_email": signed_data["user_email"],
        "access_level": signed_data["access_level"],
        "timestamp": timestamp,
        "nonce": nonce,
    }
    payload = json.dumps(payload_dict, sort_keys=True)

    # Compute signature
    signature = _compute_signature(payload, secret_key)
    signed_data["signature"] = signature

    logger.debug(
        "signed_auth_data_for_with_timestamp",
        auth_data=auth_data["user_email"],
        timestamp=timestamp,
    )

    return signed_data


def validate_auth_data(signed_auth_data: dict[str, Any]) -> dict[str, Any]:
    """Validate signed authorization data.

    This function verifies the HMAC signature and checks that the data hasn't
    expired based on the timestamp.

    Args:
        signed_auth_data: The signed authorization data to validate

    Returns:
        The original auth data (without signature, timestamp, nonce) if valid

    Raises:
        AuthDataTamperedError: If the signature is invalid
        AuthDataExpiredError: If the auth data has expired
        ValueError: If required fields are missing or secret key is not configured

    """
    # Validate required fields
    required_fields = [
        "allowed_agents",
        "user_email",
        "access_level",
        "timestamp",
        "nonce",
        "signature",
    ]
    missing_fields = [
        field for field in required_fields if field not in signed_auth_data
    ]
    if missing_fields:
        raise ValueError(f"Missing required fields: {', '.join(missing_fields)}")

    # Get secret key
    secret_key = _get_secret_key()

    # Extract fields
    timestamp = signed_auth_data["timestamp"]
    provided_signature = signed_auth_data["signature"]

    # Check expiration
    current_time = int(time.time())
    age = current_time - timestamp
    if age > settings.SLACK_AUTH_DATA_TTL:
        logger.warning(
            "Auth data expired (age: %ds, TTL: %ds)",
            age,
            settings.SLACK_AUTH_DATA_TTL,
        )
        raise AuthDataExpiredError("Authorization expired")

    if age < 0:
        logger.warning("auth_data_has_timestamp_in_the_future")
        raise AuthDataTamperedError("Authorization data is invalid")

    # Recreate canonical payload
    payload_dict = {
        "allowed_agents": signed_auth_data["allowed_agents"],
        "user_email": signed_auth_data["user_email"],
        "access_level": signed_auth_data["access_level"],
        "timestamp": timestamp,
        "nonce": signed_auth_data["nonce"],
    }
    payload = json.dumps(payload_dict, sort_keys=True)

    # Compute expected signature
    expected_signature = _compute_signature(payload, secret_key)

    # Compare signatures (constant-time comparison to prevent timing attacks)
    if not hmac.compare_digest(expected_signature, provided_signature):
        logger.warning("invalid_signature_for_auth_data")
        raise AuthDataTamperedError("Authorization data signature is invalid")

    # Reject replayed nonces — checked AFTER signature so we don't burn a valid
    # nonce on a tampered payload.
    _check_and_record_nonce(
        signed_auth_data["user_email"],
        signed_auth_data["nonce"],
        settings.SLACK_AUTH_DATA_TTL,
    )

    # Return the original auth data (without signature metadata)
    validated_data = {
        "allowed_agents": signed_auth_data["allowed_agents"],
        "user_email": signed_auth_data["user_email"],
        "access_level": signed_auth_data["access_level"],
    }

    logger.debug("successfully_validated_auth_data")

    return validated_data
