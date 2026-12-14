"""Direct Supabase storage helpers for Web Quality Automation Engineer long-term memory.

Credentials and procedures are stored under ``app_name = 'discovery_agent'`` in
``storage_app_states`` in a **single shared row** (``user_email = 'shared'``) —
one credential/procedure store for all users and all entry-points (Slack
orchestrator, cron, CI dispatch, direct endpoint).  Credentials saved in any
session are visible to every future session, regardless of who saved them.

Using ``tool_context.state`` or ``callback_context.state`` with an ``app:`` prefix
would route to whichever app the *current session* belongs to.  When the Web Quality
Automation Engineer runs as a sub-agent inside the slack orchestrator that would be
``slack_orchestrator`` — a different row.  These helpers bypass that routing and
always target ``discovery_agent`` explicitly.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from typing import Any

from postgrest.exceptions import APIError as PostgRESTAPIError

from src.logging import get_logger
from src.supabase.client import create_patched_client
from src.supabase.retry import RETRYABLE_NETWORK_EXCEPTIONS
from supabase import Client

logger = get_logger(__name__)

# Scoped locks to serialise read-modify-write operations and prevent
# concurrent requests from silently dropping each other's credential/procedure
# updates.  With the shared scope this is effectively a single global lock.
_SCOPE_LOCKS: dict[str, threading.Lock] = {}
_SCOPE_LOCKS_GUARD = threading.Lock()


def _get_scope_lock(user_email: str | None) -> threading.Lock:
    """Return a lock unique to the discovery_agent user scope."""
    from src.config.settings import settings

    scope = f"{settings.DISCOVERY_AGENT_MEMORY_APP_NAME}:{_normalize_user_email(user_email)}"
    with _SCOPE_LOCKS_GUARD:
        if scope not in _SCOPE_LOCKS:
            _SCOPE_LOCKS[scope] = threading.Lock()
        return _SCOPE_LOCKS[scope]


def _execute_with_retry(call: Callable[[], Any], context: str = "") -> Any:
    """Execute a Supabase query with retry on transient server/network errors (5xx, OSError).

    Sync helper — callers on the FastAPI event loop must wrap via
    ``asyncio.to_thread`` (see credential callbacks/tools). ``time.sleep`` here
    is only safe off-loop.
    """
    from src.config.settings import settings

    max_retries = settings.SUPABASE_MAX_RETRIES
    backoff_base = settings.SUPABASE_BACKOFF_BASE
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return call()
        except PostgRESTAPIError as exc:
            if exc.code and str(exc.code).startswith("4"):
                raise
            last_error = exc
        except RETRYABLE_NETWORK_EXCEPTIONS as exc:
            last_error = exc
        if attempt < max_retries:
            backoff = backoff_base * (2**attempt) + random.uniform(0, backoff_base)  # nosec B311
            logger.warning(
                "memory_storage: transient error%s on attempt %d/%d — retrying in %.1fs: %s",
                f" [{context}]" if context else "",
                attempt + 1,
                max_retries + 1,
                backoff,
                last_error,
            )
            time.sleep(backoff)
    ctx = f" [{context}]" if context else ""
    raise RuntimeError(
        f"Supabase call failed after {max_retries + 1} attempts{ctx}: {last_error}"
    ) from last_error


_client: Client | None = None


def _discovery_app_name() -> str:
    from src.config.settings import settings

    return settings.DISCOVERY_AGENT_MEMORY_APP_NAME


def _credentials_state_key() -> str:
    from src.config.settings import settings

    return settings.DISCOVERY_AGENT_CREDENTIALS_STATE_KEY


def _procedures_state_key() -> str:
    from src.config.settings import settings

    return settings.DISCOVERY_AGENT_PROCEDURES_STATE_KEY


def _get_client() -> Client:
    """Return (or lazily create) the shared Supabase client."""
    global _client
    if _client is None:
        from src.config.settings import settings

        url = settings.CORE_AUTOMATION_SUPABASE_URL
        key = settings.CORE_AUTOMATION_SUPABASE_API_KEY
        if not url or not key:
            raise RuntimeError(
                "CORE_AUTOMATION_SUPABASE_URL and CORE_AUTOMATION_SUPABASE_API_KEY "
                "must be set for discovery_agent credential storage."
            )
        _client = create_patched_client(url, key)
    return _client


# Single shared scope for all credential/procedure memory: every user and every
# entry-point (Slack, cron, CI, direct endpoint) reads and writes this one row.
# Non-empty so the discovery_agent_credentials / discovery_agent_procedures
# views (which filter user_email <> '') expose it.
_SHARED_USER_SCOPE = "shared"


def _normalize_user_email(user_email: str | None) -> str:
    """Return the shared scope — per-user separation was removed intentionally.

    The parameter is kept so existing callers pass-through without changes;
    its value is ignored.
    """
    return _SHARED_USER_SCOPE


def _ensure_storage_app(client: Client) -> None:
    """Ensure the discovery_agent parent row exists in storage_apps."""
    existing = _execute_with_retry(
        client.table("storage_apps")
        .select("app_name")
        .eq("app_name", _discovery_app_name())
        .execute,
        "ensure_storage_app:check",
    )
    if not existing.data:
        _execute_with_retry(
            client.table("storage_apps")
            .insert({"app_name": _discovery_app_name()})
            .execute,
            "ensure_storage_app:insert",
        )


def _read_state(user_email: str | None = None) -> dict:
    """Return the full state dict for the user-scoped row (never None)."""
    from src.config.settings import settings

    # Persistent credential/procedure memory is optional for local browser
    # work. Reads are empty until configured; writes still require Supabase
    # and fail explicitly rather than claiming that credentials were saved.
    if (
        not settings.CORE_AUTOMATION_SUPABASE_URL
        and not settings.CORE_AUTOMATION_SUPABASE_API_KEY
    ):
        return {}
    scoped_email = _normalize_user_email(user_email)
    res = _execute_with_retry(
        _get_client()
        .table("storage_app_states")
        .select("state")
        .eq("app_name", _discovery_app_name())
        .eq("user_email", scoped_email)
        .execute,
        "read_state",
    )
    if res.data:
        return dict(res.data[0]["state"] or {})
    return {}


def _write_state(state: dict, user_email: str | None = None) -> None:
    """Upsert the full state dict for the user-scoped row."""
    scoped_email = _normalize_user_email(user_email)
    client = _get_client()
    _ensure_storage_app(client)
    res = _execute_with_retry(
        client.table("storage_app_states")
        .select("app_name")
        .eq("app_name", _discovery_app_name())
        .eq("user_email", scoped_email)
        .execute,
        "write_state:check",
    )
    if res.data:
        _execute_with_retry(
            client.table("storage_app_states")
            .update({"state": state})
            .eq("app_name", _discovery_app_name())
            .eq("user_email", scoped_email)
            .execute,
            "write_state:update",
        )
    else:
        _execute_with_retry(
            client.table("storage_app_states")
            .insert(
                {
                    "app_name": _discovery_app_name(),
                    "user_email": scoped_email,
                    "state": state,
                }
            )
            .execute,
            "write_state:insert",
        )


# ---------------------------------------------------------------------------
# Credential helpers
# ---------------------------------------------------------------------------


def get_credentials(user_email: str | None = None) -> dict[str, str]:
    """Return the current credential store for *user_email* (never None)."""
    return dict(_read_state(user_email).get(_credentials_state_key()) or {})


def set_credentials(credentials: dict[str, str], user_email: str | None = None) -> None:
    """Persist an updated credential store for *user_email* (atomic read-modify-write)."""

    def replace(current: dict[str, str]) -> None:
        current.clear()
        current.update(credentials)

    mutate_credentials(replace, user_email)


def mutate_credentials[T](
    mutator: Callable[[dict[str, str]], T],
    user_email: str | None = None,
) -> T:
    """Atomically mutate credentials within this process and return a result.

    Callers must perform their complete read-modify-write through *mutator*;
    reading credentials before calling ``set_credentials`` can otherwise lose
    an update from a concurrent agent callback.
    """
    with _get_scope_lock(user_email):
        state = _read_state(user_email)
        credentials = dict(state.get(_credentials_state_key()) or {})
        result = mutator(credentials)
        state[_credentials_state_key()] = credentials
        _write_state(state, user_email)
        return result


# ---------------------------------------------------------------------------
# Procedure helpers
# ---------------------------------------------------------------------------


def get_procedures(user_email: str | None = None) -> dict[str, str]:
    """Return the current procedure store for *user_email* (never None)."""
    return dict(_read_state(user_email).get(_procedures_state_key()) or {})


def set_procedures(procedures: dict[str, str], user_email: str | None = None) -> None:
    """Persist an updated procedure store for *user_email* (atomic read-modify-write)."""
    with _get_scope_lock(user_email):
        state = _read_state(user_email)
        state[_procedures_state_key()] = procedures
        _write_state(state, user_email)
