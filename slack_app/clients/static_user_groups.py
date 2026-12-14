"""Built-in user → group lookup for Slack authorization (no identity provider)."""

from __future__ import annotations

from collections.abc import Iterable

from src.logging import get_logger

logger = get_logger(__name__)

# Labels the built-in provider reports; only SlackAuthorizationService sees them.
STATIC_WRITE_GROUP = "conductor-write"
STATIC_READ_GROUP = "conductor-read"


class StaticUserGroups:
    """Answer ``get_user_groups_by_email`` from configured email lists.

    Drop-in replacement for ``OktaClient`` in ``SlackAuthorizationService``:
    emails in *write_emails* get the write group, emails in *read_emails* the
    read group, and everyone else no group (access-request only).
    """

    def __init__(
        self,
        write_emails: Iterable[str],
        read_emails: Iterable[str],
        write_group: str = STATIC_WRITE_GROUP,
        read_group: str = STATIC_READ_GROUP,
    ) -> None:
        self._write = frozenset(e.strip().lower() for e in write_emails if e.strip())
        self._read = frozenset(e.strip().lower() for e in read_emails if e.strip())
        self.write_group = write_group
        self.read_group = read_group
        logger.info(
            "static_user_groups_initialized",
            write_users=len(self._write),
            read_users=len(self._read),
        )

    def get_user_groups_by_email(self, email: str) -> list[str]:
        """Return the groups for *email*; write implies read."""
        key = (email or "").strip().lower()
        if not key:
            return []
        if key in self._write:
            return [self.write_group, self.read_group]
        if key in self._read:
            return [self.read_group]
        return []

    def close(self) -> None:
        """No resources to release (parity with ``OktaClient``)."""
