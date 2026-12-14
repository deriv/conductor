"""ADK tools for managing long-term memory in the Web Quality Automation Engineer.

Two stores are maintained, both persisted in ``storage_app_states`` under
``app_name = 'discovery_agent'`` in a single shared row — surviving every
session restart and shared across all users and all entry-points (Slack
orchestrator, cron, CI dispatch, direct endpoint).

Writes bypass ``tool_context.state`` intentionally.  ADK routes ``app:*`` state
keys to ``storage_app_states`` using the *current session's* ``app_name``.  When
the Web Quality Automation Engineer runs as a sub-agent of the slack orchestrator
the session's ``app_name`` is ``slack_orchestrator``, which would store credentials
in the wrong row.  Direct Supabase writes always target
``(app_name='discovery_agent', user_email='shared')``.

**Credential store** (``_credentials`` key inside the discovery_agent state JSON)
  Simple key/value pairs for login details, tokens, URLs, env flags, etc.

  - ``save_credential``   — upsert a credential
  - ``update_credential`` — update an existing credential (fails if not found)
  - ``delete_credential`` — remove a credential

**Procedure store** (``_procedures`` key inside the discovery_agent state JSON)
  Named step-by-step flows for common test actions (login, signup, checkout…).
  Each procedure is stored as a plain-text string of numbered steps.

  - ``save_procedure``      — upsert a procedure
  - ``update_procedure``   — replace an existing procedure (fails if not found)
  - ``delete_procedure``   — remove a procedure
  - ``search_procedures``  — find procedures by name or step content (pass ``""`` to list all)

Credential values are never echoed back in tool responses to avoid leaking
secrets in logs or conversation history.
"""

import re

from google.adk.tools.tool_context import (
    ToolContext,  # noqa: F401 — kept for tool signatures
)

from src.logging import get_logger

from ..memory_storage import (
    get_procedures as _get_procedures_direct,
)
from ..memory_storage import (
    mutate_credentials as _mutate_credentials_direct,
)
from ..memory_storage import (
    set_procedures as _set_procedures_direct,
)

logger = get_logger(__name__)

# Test-account passwords are the only secrets allowed in credential memory.
_PASSWORD_KEY_RE = re.compile(r"(?:^|_)(?:password|passwd|pwd)$", re.IGNORECASE)
# API keys, access keys, tokens, and other infrastructure secrets must not be stored.
_FORBIDDEN_SECRET_KEY_RE = re.compile(
    r"(?:api[_-]?key|api[_-]?secret|access[_-]?key|secret[_-]?key|(?:^|_)secret$|"
    r"private[_-]?key|bearer|(?:^|_)(?:auth[_-]?)?token$|gh_token|pat$|"
    r"client[_-]?secret|refresh[_-]?token|session[_-]?token)",
    re.IGNORECASE,
)
# Env-style infra credentials (service prefixes) — never store in the credential view.
_FORBIDDEN_INFRA_PREFIX_RE = re.compile(
    r"^(?:TESTMU_|LT_|OPENAI_|MAILISK_|BINANCE_|AWS_|GH_|GITHUB_|LITELLM_|"
    r"SUPABASE_|DATADOG_|DD_|ANTHROPIC_|SLACK_)",
    re.IGNORECASE,
)

_FORBIDDEN_SECRET_MESSAGE = (  # nosec B105 - not a password, this is an error message
    "Credential memory may only store test-account credentials (emails, usernames, "
    "login passwords) and non-secret test context (URLs, environment, branch). "
    "Do not store API keys, access keys, tokens, or other secrets — those belong in "
    "environment / secret managers, not the discovery credential view."
)
_MIN_STORED_PASSWORD_LENGTH = 8


def credential_key_is_password(key: str) -> bool:
    """Return whether *key* identifies an allowed test-account password."""
    return bool(_PASSWORD_KEY_RE.search((key or "").strip()))


def credential_key_forbidden(key: str) -> str | None:
    """Return an error message if *key* must not be stored, else ``None``.

    Test-account password keys (e.g. ``password``, ``client_password``,
    ``TEST_PASSWORD``) are allowed. API keys, access keys, tokens, and similar
    infrastructure secrets are rejected.
    """
    normalized = (key or "").strip()
    if not normalized:
        return "Credential key cannot be empty"
    if credential_key_is_password(normalized):
        return None
    if _FORBIDDEN_INFRA_PREFIX_RE.match(normalized) or _FORBIDDEN_SECRET_KEY_RE.search(
        normalized
    ):
        return _FORBIDDEN_SECRET_MESSAGE
    return None


def credential_value_invalid(key: str, value: str) -> str | None:
    """Return an error when a stored password is unsafe for response redaction."""
    if (
        credential_key_is_password(key)
        and len((value or "").strip()) < _MIN_STORED_PASSWORD_LENGTH
    ):
        return "Stored passwords must contain at least 8 non-whitespace characters."
    return None


def save_credential(key: str, value: str, tool_context: ToolContext) -> dict:
    """Save or overwrite a credential in long-term memory.

    Stores a key/value credential in the shared, persistent credential store
    that survives across all sessions and all users of the Web Quality Automation Engineer.
    If a credential with the same key already exists its value is overwritten.

    Args:
        key: Credential identifier in snake_case (e.g. ``username``,
            ``client_password``, ``target_url``). Must not be an API key,
            access key, token, or other infrastructure secret — only test-account
            passwords and non-secret test context are allowed.
        value: The credential value to store.
        tool_context: ADK tool context providing access to session state.

    Returns:
        A dict with ``saved=True``, ``key``, and ``updated`` (True if an
        existing value was replaced, False if this is a new entry).
        The value is never included in the response.

    """
    if not key or not key.strip():
        return {"error": "key_required", "message": "Credential key cannot be empty"}
    if not value:
        return {
            "error": "value_required",
            "message": "Credential value cannot be empty",
        }

    key = key.strip()
    forbidden = credential_key_forbidden(key)
    if forbidden:
        return {"error": "forbidden_secret", "key": key, "message": forbidden}
    invalid = credential_value_invalid(key, value)
    if invalid:
        return {"error": "invalid_value", "key": key, "message": invalid}

    def save(credentials: dict[str, str]) -> bool:
        was_update = key in credentials
        credentials[key] = value
        return was_update

    was_update = _mutate_credentials_direct(save)

    action = "Updated" if was_update else "Saved"
    logger.info("credentialmemory_credential_key", action=action, key=key)

    return {"saved": True, "key": key, "updated": was_update}


def update_credential(key: str, value: str, tool_context: ToolContext) -> dict:
    """Update an existing credential in long-term memory.

    Unlike ``save_credential``, this tool only succeeds when the key already
    exists.  Use it when the user provides a value that differs from what is
    currently stored — this makes the intent explicit and prevents accidental
    creation of new entries.

    Args:
        key: The credential key to update.
        value: The new credential value.
        tool_context: ADK tool context providing access to session state.

    Returns:
        A dict with ``updated=True`` and ``key`` on success, or
        ``error="not_found"`` if the key does not exist yet.
        The value is never included in the response.

    """
    if not key or not key.strip():
        return {"error": "key_required", "message": "Credential key cannot be empty"}
    if not value:
        return {
            "error": "value_required",
            "message": "Credential value cannot be empty",
        }

    key = key.strip()
    forbidden = credential_key_forbidden(key)
    if forbidden:
        return {"error": "forbidden_secret", "key": key, "message": forbidden}
    invalid = credential_value_invalid(key, value)
    if invalid:
        return {"error": "invalid_value", "key": key, "message": invalid}

    def update(credentials: dict[str, str]) -> bool:
        if key not in credentials:
            return False
        credentials[key] = value
        return True

    updated = _mutate_credentials_direct(update)

    if not updated:
        logger.info(
            f"[CredentialMemory] update_credential: key '{key}' not found — "
            "call save_credential to create it"
        )
        return {
            "error": "not_found",
            "key": key,
            "message": (
                f"No stored credential with key '{key}'. "
                "Use save_credential to create it."
            ),
        }

    logger.info("credentialmemory_updated_credential_key", key=key)
    return {"updated": True, "key": key}


def delete_credential(key: str, tool_context: ToolContext) -> dict:
    """Remove a credential from long-term memory.

    Args:
        key: The credential key to remove.
        tool_context: ADK tool context providing access to session state.

    Returns:
        A dict with ``deleted=True`` and ``key`` on success, or
        ``error="not_found"`` if the key did not exist.

    """
    if not key or not key.strip():
        return {"error": "key_required", "message": "Credential key cannot be empty"}

    key = key.strip()

    def delete(credentials: dict[str, str]) -> bool:
        if key not in credentials:
            return False
        del credentials[key]
        return True

    deleted = _mutate_credentials_direct(delete)

    if not deleted:
        return {"error": "not_found", "key": key}

    logger.info("credentialmemory_deleted_credential_key", key=key)
    return {"deleted": True, "key": key}


# ---------------------------------------------------------------------------
# Procedure memory tools
# ---------------------------------------------------------------------------


def save_procedure(name: str, steps: str, tool_context: ToolContext) -> dict:
    r"""Save or overwrite a named test procedure in long-term memory.

    A procedure is a named, reusable sequence of steps for a common test flow
    (e.g. ``login``, ``signup``, ``checkout``).  It is stored as a plain-text
    string of numbered steps and re-injected into context at the start of every
    turn so the agent never needs to rediscover the same flow.

    Args:
        name: Procedure name in snake_case (e.g. ``login``, ``admin_login``,
            ``create_account``).
        steps: The step-by-step instructions as a plain-text string.
            Use numbered lines for clarity, e.g.:
            ``"1. Navigate to /login\\n2. Enter username\\n3. Enter password\\n4. Click Submit"``
        tool_context: ADK tool context providing access to session state.

    Returns:
        A dict with ``saved=True``, ``name``, and ``updated`` (True if an
        existing procedure was replaced).

    """
    if not name or not name.strip():
        return {"error": "name_required", "message": "Procedure name cannot be empty"}
    if not steps or not steps.strip():
        return {"error": "steps_required", "message": "Procedure steps cannot be empty"}

    name = name.strip()
    procedures = _get_procedures_direct()
    was_update = name in procedures
    procedures[name] = steps.strip()
    _set_procedures_direct(procedures)

    action = "Updated" if was_update else "Saved"
    logger.info("procedurememory_procedure", action=action, name=name)
    return {"saved": True, "name": name, "updated": was_update}


def update_procedure(name: str, steps: str, tool_context: ToolContext) -> dict:
    """Replace the steps of an existing procedure in long-term memory.

    Unlike ``save_procedure``, this tool only succeeds when the procedure
    already exists.  Use it when the user describes a revised or corrected flow
    for a procedure that was previously discovered.

    Args:
        name: The procedure name to update.
        steps: The new step-by-step instructions as a plain-text string.
        tool_context: ADK tool context providing access to session state.

    Returns:
        A dict with ``updated=True`` and ``name`` on success, or
        ``error="not_found"`` if the procedure does not exist yet.

    """
    if not name or not name.strip():
        return {"error": "name_required", "message": "Procedure name cannot be empty"}

    name = name.strip()
    procedures = _get_procedures_direct()

    if name not in procedures:
        logger.info(
            f"[ProcedureMemory] update_procedure: '{name}' not found — "
            "call save_procedure to create it"
        )
        return {
            "error": "not_found",
            "name": name,
            "message": (
                f"No stored procedure named '{name}'. Use save_procedure to create it."
            ),
        }

    procedures[name] = steps.strip()
    _set_procedures_direct(procedures)

    logger.info("procedurememory_updated_procedure", name=name)
    return {"updated": True, "name": name}


def delete_procedure(name: str, tool_context: ToolContext) -> dict:
    """Remove a named procedure from long-term memory.

    Args:
        name: The procedure name to remove.
        tool_context: ADK tool context providing access to session state.

    Returns:
        A dict with ``deleted=True`` and ``name`` on success, or
        ``error="not_found"`` if the procedure did not exist.

    """
    if not name or not name.strip():
        return {"error": "name_required", "message": "Procedure name cannot be empty"}

    name = name.strip()
    procedures = _get_procedures_direct()

    if name not in procedures:
        return {"error": "not_found", "name": name}

    del procedures[name]
    _set_procedures_direct(procedures)

    logger.info("procedurememory_deleted_procedure", name=name)
    return {"deleted": True, "name": name}


def search_procedures(query: str, tool_context: ToolContext) -> dict:
    """Search stored procedures by name or step content.

    Scans all stored procedures and returns those whose name or steps contain
    the query string (case-insensitive).  Useful when the procedure store is
    large and you need to find a specific flow without receiving the full
    injected block.  Also serves as a plain listing tool when ``query`` is
    an empty string — in that case all procedures are returned.

    Args:
        query: Search string matched case-insensitively against procedure names
            and step text.  Pass an empty string ``""`` to list all procedures.
        tool_context: ADK tool context providing access to session state.

    Returns:
        A dict with ``results`` (list of ``{name, steps}`` dicts for matches)
        and ``count``.

    """
    procedures = _get_procedures_direct()
    needle = query.strip().lower()

    if needle:
        matches = {
            name: steps
            for name, steps in procedures.items()
            if needle in name.lower() or needle in steps.lower()
        }
    else:
        matches = dict(procedures)

    results = [{"name": name, "steps": steps} for name, steps in matches.items()]
    logger.info("procedurememory_search_procedures_found_match_es", len=len(results))
    return {"results": results, "count": len(results)}
