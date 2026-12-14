"""Service for handling Slack bot authorization.

Group membership comes from a pluggable lookup: the built-in email lists
(``StaticUserGroups``, the default) or Okta (``OktaClient``, optional).
"""

import threading
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from src.config.settings import settings
from src.logging import get_logger

logger = get_logger(__name__)


class UserGroupLookup(Protocol):
    """Anything that can list a user's group names by email."""

    def get_user_groups_by_email(self, email: str) -> list[str]: ...


@dataclass
class _AuthCacheEntry:
    """Cached authorization outcome for a user email."""

    expires_at: float
    is_authorized: bool
    reason: str
    metadata: dict[str, Any]


class SlackAuthorizationService:
    """Service to handle user authorization for Slack bot access."""

    def __init__(
        self,
        group_lookup: UserGroupLookup,
        read_group_name: str,
        write_group_name: str,
        read_only_agents: list[str] | None = None,
    ) -> None:
        """Initialize the authorization service.

        Args:
            group_lookup: Source of user groups (built-in lists or Okta)
            read_group_name: Group name that grants read-only access
            write_group_name: Group name that grants full access
            read_only_agents: List of agent names that read-only users can access

        """
        self.group_lookup = group_lookup
        self.read_group_name = read_group_name
        self.write_group_name = write_group_name
        self.read_only_agents = read_only_agents or []
        self._auth_cache: dict[str, _AuthCacheEntry] = {}
        self._auth_cache_lock = threading.Lock()

        logger.info(
            "authorization_service_initialized",
            read_group_name=read_group_name,
            write_group_name=write_group_name,
            read_only_agents=read_only_agents,
        )

    def _cache_key(self, user_email: str, requested_agent: str | None) -> str:
        return f"{user_email.lower()}|{requested_agent or ''}"

    def _get_cached_authorization(
        self, user_email: str, requested_agent: str | None
    ) -> tuple[bool, str, dict[str, Any]] | None:
        key = self._cache_key(user_email, requested_agent)
        now = time.monotonic()
        with self._auth_cache_lock:
            entry = self._auth_cache.get(key)
            if entry is None or entry.expires_at <= now:
                if entry is not None:
                    self._auth_cache.pop(key, None)
                return None
            return entry.is_authorized, entry.reason, dict(entry.metadata)

    def _store_cached_authorization(
        self,
        user_email: str,
        requested_agent: str | None,
        result: tuple[bool, str, dict[str, Any]],
    ) -> None:
        is_authorized, reason, metadata = result
        key = self._cache_key(user_email, requested_agent)
        ttl = max(1, int(settings.SLACK_AUTH_DATA_TTL))
        with self._auth_cache_lock:
            self._auth_cache[key] = _AuthCacheEntry(
                expires_at=time.monotonic() + ttl,
                is_authorized=is_authorized,
                reason=reason,
                metadata=dict(metadata),
            )

    def check_user_authorization(
        self, user_email: str, requested_agent: str | None = None
    ) -> tuple[bool, str, dict[str, Any]]:
        """Check if a user is authorized to access the bot and specific agents.

        Args:
            user_email: User's email address from Slack
            requested_agent: The agent being requested (optional)

        Returns:
            Tuple of (is_authorized, reason, metadata):
                - is_authorized: True if user is authorized
                - reason: Explanation of authorization decision
                - metadata: Additional information (groups, access_level, etc.)

        """
        cached = self._get_cached_authorization(user_email, requested_agent)
        if cached is not None:
            logger.debug("authorization_cache_hit", user_email=user_email)
            return cached

        try:
            user_groups = self.group_lookup.get_user_groups_by_email(user_email)
            user_groups = user_groups or []  # Ensure it's a list even if None

            # Check if user has write access (full access to all agents)
            if user_groups and self.write_group_name in user_groups:
                logger.info(
                    "user_has_write_access_member_of",
                    user_email=user_email,
                    write_group_name=self.write_group_name,
                )
                result = (
                    True,
                    f"Full access granted - member of '{self.write_group_name}' group",
                    {
                        "user_email": user_email,
                        "groups": user_groups,
                        "access_level": "write",
                        "allowed_agents": "all",
                    },
                )
                self._store_cached_authorization(user_email, requested_agent, result)
                return result

            # Check if user has read access (limited to specific agents)
            if user_groups and self.read_group_name in user_groups:
                logger.info(
                    "user_has_read_access_member_of",
                    user_email=user_email,
                    read_group_name=self.read_group_name,
                )

                # If a specific agent is requested, check if it's in the allowed list
                if requested_agent:
                    if requested_agent in self.read_only_agents:
                        result = (
                            True,
                            f"Read-only access granted to agent '{requested_agent}'",
                            {
                                "user_email": user_email,
                                "groups": user_groups,
                                "access_level": "read",
                                "allowed_agents": self.read_only_agents,
                                "requested_agent": requested_agent,
                            },
                        )
                        self._store_cached_authorization(
                            user_email, requested_agent, result
                        )
                        return result
                    else:
                        # Log detailed information server-side for debugging
                        logger.warning(
                            "user_requested_unauthorized_agent",
                            user_email=user_email,
                            requested_agent=requested_agent,
                            allowed_agents=self.read_only_agents,
                        )
                        # Return generic error message to user (avoid leaking agent list)
                        result = (
                            False,
                            f"Access denied - you have read-only access and the agent '{requested_agent}' is not available to you. "
                            "Please contact your administrator for access to additional agents.",
                            {
                                "user_email": user_email,
                                "groups": user_groups,
                                "access_level": "read",
                                "allowed_agents": self.read_only_agents,
                                "requested_agent": requested_agent,
                            },
                        )
                        self._store_cached_authorization(
                            user_email, requested_agent, result
                        )
                        return result
                else:
                    # No specific agent requested, return general read access approval
                    # Note: No default agent assignment - user must explicitly request an agent
                    result = (
                        True,
                        f"Read-only access granted - member of '{self.read_group_name}' group",
                        {
                            "user_email": user_email,
                            "groups": user_groups,
                            "access_level": "read",
                            "allowed_agents": self.read_only_agents,
                        },
                    )
                    self._store_cached_authorization(
                        user_email, requested_agent, result
                    )
                    return result

            # User is not in read or write groups — limited to access-request flow only.
            logger.warning(
                "user_not_in_conductor_groups",
                user_email=user_email,
                groups=user_groups,
            )
            logger.info(
                "user_granted_access_request_only",
                user_email=user_email,
                groups=user_groups,
            )
            result = (
                True,
                "You may submit an Conductor access request for yourself or for a colleague you @mention.",
                {
                    "user_email": user_email,
                    "groups": user_groups,
                    "access_level": "access_request",
                    "allowed_agents": ["slack_orchestrator"],
                },
            )
            self._store_cached_authorization(user_email, requested_agent, result)
            return result

        except httpx.HTTPStatusError as e:
            logger.error(
                f"HTTP error checking authorization for user {user_email}: {e.response.status_code} - {e}",
                exc_info=True,
            )
            return (
                False,
                "Access denied - error communicating with authorization service. Please contact administrator.",
                {
                    "user_email": user_email,
                    "error": "http_error",
                    "status_code": e.response.status_code,
                },
            )
        except httpx.RequestError as e:
            logger.error(
                f"Network error checking authorization for user {user_email}: {e}",
                exc_info=True,
            )
            return (
                False,
                "Access denied - network error validating authorization. Please try again or contact administrator.",
                {"user_email": user_email, "error": "network_error"},
            )
        except ValueError as e:
            logger.error(
                f"Invalid data while checking authorization for user {user_email}: {e}",
                exc_info=True,
            )
            return (
                False,
                "Access denied - invalid data during authorization. Please contact administrator.",
                {"user_email": user_email, "error": "invalid_data"},
            )

    def get_allowed_agents_for_user(self, user_email: str) -> list[str] | str:
        """Get the list of agents a user is allowed to access.

        Args:
            user_email: User's email address from Slack

        Returns:
            List of allowed agent names, or "all" for write access users, or empty list if not authorized

        """
        is_authorized, _, metadata = self.check_user_authorization(user_email)

        if not is_authorized:
            return []

        allowed_agents = metadata.get("allowed_agents", [])
        if allowed_agents == "all":
            return "all"

        return allowed_agents if isinstance(allowed_agents, list) else []
