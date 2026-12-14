"""Okta API client for fetching user information and groups."""

import re
import time
from collections import defaultdict
from dataclasses import dataclass
from http import HTTPStatus
from threading import Lock
from types import TracebackType
from typing import Any
from urllib.parse import quote

import httpx

from src.logging import get_logger

logger = get_logger(__name__)


class SecureHttpClient:
    """Wrapper around httpx.Client that redacts sensitive headers in repr."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the secure HTTP client wrapper.

        Args:
            *args: Positional arguments to pass to httpx.Client
            **kwargs: Keyword arguments to pass to httpx.Client

        """
        self._client = httpx.Client(*args, **kwargs)

    def __repr__(self) -> str:
        """Return a safe representation that redacts Authorization headers."""
        return f"<SecureHttpClient(timeout={self._client.timeout})>"

    def __getattr__(self, name: str) -> Any:
        """Delegate all attribute access to the underlying httpx.Client."""
        return getattr(self._client, name)

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()


@dataclass
class RateLimitEntry:
    """Rate limit tracking entry."""

    count: int
    window_start: float


class OktaClient:
    """Client for interacting with Okta API with rate limiting."""

    # RFC 5322 compliant email regex with strict validation
    # Disallows consecutive dots, leading/trailing dots, and path traversal patterns
    EMAIL_REGEX = re.compile(
        r"^[a-zA-Z0-9][a-zA-Z0-9._%-]*[a-zA-Z0-9]@"
        r"[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?)*"
        r"\.[a-zA-Z]{2,}$"
    )
    # Maximum email length per RFC 5321
    MAX_EMAIL_LENGTH = 254
    # Dangerous characters that should never appear in an email
    DANGEROUS_CHARS = frozenset(["/", "\\", "\0", "..", "\n", "\r", "\t"])

    def __init__(
        self,
        okta_domain: str,
        okta_api_token: str,
        timeout: float = 30.0,
        rate_limit_max_requests: int = 10,  # Max requests per window
        rate_limit_window: int = 60,  # Window in seconds
    ) -> None:
        """Initialize the Okta client.

        Args:
            okta_domain: Okta domain (e.g., https://your-domain.okta.com)
            okta_api_token: Okta API token for authentication
            timeout: Request timeout in seconds (default: 30)
            rate_limit_max_requests: Maximum requests per user per window (default: 10)
            rate_limit_window: Rate limit window in seconds (default: 60)

        """
        self.okta_domain = okta_domain.rstrip("/")
        self.okta_api_token = okta_api_token
        self.timeout = timeout
        self.rate_limit_max_requests = rate_limit_max_requests
        self.rate_limit_window = rate_limit_window

        # Thread-safe rate limiting
        self._rate_limits: dict[str, RateLimitEntry] = defaultdict(
            lambda: RateLimitEntry(count=0, window_start=time.time())
        )
        self._rate_limit_lock = Lock()

        self._http_client = SecureHttpClient(
            timeout=self.timeout,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"SSWS {self.okta_api_token}",
            },
            verify=True,
        )

    def _check_rate_limit(self, identifier: str) -> bool:
        """Check if the request is within rate limits.

        Args:
            identifier: Unique identifier for rate limiting (e.g., email)

        Returns:
            True if request is allowed, False if rate limited

        """
        current_time = time.time()

        with self._rate_limit_lock:
            entry = self._rate_limits[identifier]

            # Reset window if expired
            if current_time - entry.window_start >= self.rate_limit_window:
                entry.count = 0
                entry.window_start = current_time

            # Check if rate limit exceeded
            if entry.count >= self.rate_limit_max_requests:
                logger.warning(
                    f"Rate limit exceeded for {identifier}: "
                    f"{entry.count} requests in current window"
                )
                return False

            # Increment counter
            entry.count += 1
            return True

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        """Get user information by email address.

        Args:
            email: User's email address

        Returns:
            User information dictionary or None if user not found

        Raises:
            httpx.HTTPStatusError: If the request fails
            httpx.RequestError: If there's a connection error

        """
        # Validate email length
        if len(email) > self.MAX_EMAIL_LENGTH:
            logger.warning(
                "email_exceeds_maximum_length",
                len=len(email),
                max_email_length=self.MAX_EMAIL_LENGTH,
            )
            return None

        # Check for dangerous characters that could indicate path traversal or injection
        if any(char in email for char in self.DANGEROUS_CHARS):
            logger.warning("email_contains_dangerous_characters", email=email)
            return None

        # Check for consecutive dots which could be used in path traversal
        if ".." in email:
            logger.warning("email_contains_consecutive_dots", email=email)
            return None

        # Validate email format with strict regex
        if not self.EMAIL_REGEX.match(email):
            logger.warning("invalid_email_format", email=email)
            return None

        # Check rate limit
        if not self._check_rate_limit(f"user_email:{email}"):
            logger.warning("rate_limit_exceeded_for_user_lookup", email=email)
            return None

        try:
            url = f"{self.okta_domain}/api/v1/users/{quote(email, safe='')}"
            logger.info("fetching_okta_user_info_for_email", email=email)

            response = self._http_client.get(url)
            response.raise_for_status()

            user_data = response.json()
            logger.info("successfully_fetched_user_info_for", email=email)
            return user_data

        except httpx.HTTPStatusError as e:
            if e.response.status_code == HTTPStatus.NOT_FOUND:
                logger.warning("user_not_found_in_okta", email=email)
                return None
            logger.error("http_error_fetching_okta_user", error=e, exc_info=True)
            raise
        except httpx.RequestError as e:
            logger.error("request_error_fetching_okta_user", error=e, exc_info=True)
            raise

    def get_user_groups(self, user_id: str, email: str) -> list[str]:
        """Get all groups that a user belongs to.

        Args:
            user_id: Okta user ID
            email: User's email address (used for unified rate limiting)

        Returns:
            List of group names the user belongs to

        Raises:
            httpx.HTTPStatusError: If the request fails
            httpx.RequestError: If there's a connection error

        """
        # Check rate limit using email for unified rate limiting across all methods
        if not self._check_rate_limit(f"user_email:{email}"):
            logger.warning("rate_limit_exceeded_for_group_lookup", email=email)
            return []

        try:
            url = f"{self.okta_domain}/api/v1/users/{user_id}/groups"
            logger.info("fetching_groups_for_okta_user_id", user_id=user_id)

            response = self._http_client.get(url)
            response.raise_for_status()

            groups_data = response.json()
            group_names = [
                group.get("profile", {}).get("name", "") for group in groups_data
            ]
            group_names = [
                name for name in group_names if name
            ]  # Filter out empty names

            logger.info(
                "user_belongs_to_groups",
                user_id=user_id,
                len=len(group_names),
                group_names=group_names,
            )
            return group_names

        except httpx.HTTPStatusError as e:
            logger.error("http_error_fetching_user_groups", error=e, exc_info=True)
            raise
        except httpx.RequestError as e:
            logger.error("request_error_fetching_user_groups", error=e, exc_info=True)
            raise

    def get_user_groups_by_email(self, email: str) -> list[str]:
        """Get all groups for a user by their email address.

        This is a convenience method that combines get_user_by_email and get_user_groups.

        Args:
            email: User's email address

        Returns:
            List of group names the user belongs to (empty list if user not found)

        Raises:
            httpx.HTTPStatusError: If the request fails
            httpx.RequestError: If there's a connection error

        """
        user = self.get_user_by_email(email)
        if not user:
            logger.warning("cannot_fetch_groups_user_not_found", email=email)
            return []

        user_id = user.get("id")
        if not user_id:
            logger.error("user_data_missing_id_field_for_email", email=email)
            return []

        return self.get_user_groups(user_id, email)

    def close(self) -> None:
        """Close the HTTP client and release resources.

        Should be called when the client is no longer needed.
        """
        self._http_client.close()
        logger.debug("okta_http_client_closed")

    def __enter__(self) -> "OktaClient":
        """Enter the context manager.

        Returns:
            self for use in with statements

        """
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Exit the context manager and close the HTTP client.

        Args:
            exc_type: Exception type if an exception occurred
            exc_val: Exception value if an exception occurred
            exc_tb: Exception traceback if an exception occurred

        """
        self.close()
