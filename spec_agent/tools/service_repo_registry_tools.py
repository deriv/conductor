"""Agent-callable tools for the service→repository registry via Supabase.

Provides read access to and agent-driven writes for the
``service_repo_registry`` table: a persistent tally of confirmed
service-to-GitHub-repository mappings used by spec_agent's Delivery Flow to
avoid re-asking which repository a service's spec belongs to once the user
has confirmed it once.

Table columns
-------------
* ``service_name`` — Normalized (lowercase, trimmed) service/capability name.
* ``repository``   — GitHub ``"owner/repo"``, e.g. ``"your-org/example-service"``.
* ``confidence``   — ``"confirmed"`` (user-confirmed or known ground truth) or
                      ``"suggested"`` (an unconfirmed hint).
* ``notes``        — Optional free-text context.
* ``updated_by``   — Who/what last confirmed this row.
* ``created_at`` / ``updated_at`` — Timestamps.

Supabase connection
-------------------
Uses the project-wide ``CORE_AUTOMATION_SUPABASE_URL`` / ``CORE_AUTOMATION_SUPABASE_API_KEY``
settings via the shared client in :mod:`src.tools.supabase_kb_client`.
"""

from __future__ import annotations

import json
from typing import Any

from src.config.settings import settings
from src.logging import get_logger
from src.tools.authz import AgentAuthorizationError, check_write_access
from src.tools.supabase_kb_client import get_supabase_client, supabase_with_retry

logger = get_logger(__name__)


def _table() -> str:
    """Return the configured service repo registry table name."""
    return settings.SERVICE_REPO_REGISTRY_SUPABASE_TABLE


def _normalize_service_name(service_name: str) -> str:
    return service_name.strip().lower()


# ---------------------------------------------------------------------------
# Agent-callable tools
# ---------------------------------------------------------------------------


def service_repo_registry_lookup(service_name: str, limit: int = 10) -> str:
    """Look up known repository mappings for a service name.

    Performs a case-insensitive substring match (ILIKE) on ``service_name``,
    so partial names work, e.g. ``"example"`` matches ``"example-service"``.
    Call this before asking the Delivery Flow repository question — a
    ``confidence: "confirmed"`` match can be presented as a strong suggestion
    instead of asking cold.

    Args:
        service_name: Partial or full service/capability name to search for.
        limit:        Maximum number of matches to return (default 10).

    Returns:
        JSON string with ``query``, ``count``, and ``matches`` (each with
        ``service_name``, ``repository``, ``confidence``, ``notes``,
        ``updated_at``).

    """
    try:
        client = get_supabase_client()

        def _fetch() -> Any:
            return (
                client.table(_table())
                .select("service_name, repository, confidence, notes, updated_at")
                .ilike("service_name", f"%{_normalize_service_name(service_name)}%")
                .order("confidence")
                .order("service_name")
                .limit(max(1, limit))
                .execute()
            )

        response = supabase_with_retry(_fetch, "service_repo_registry_lookup")
        rows: list[dict] = list(getattr(response, "data", None) or [])

        return json.dumps(
            {
                "query": service_name,
                "count": len(rows),
                "matches": rows,
            },
            indent=2,
            default=str,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error(
            "service_repo_registry_lookup_failed",
            service_name=service_name,
            error=exc,
            exc_info=True,
        )
        return json.dumps(
            {"error": str(exc), "query": service_name, "count": 0, "matches": []}
        )


def service_repo_registry_upsert(
    service_name: str,
    repository: str,
    confidence: str = "confirmed",
    notes: str | None = None,
    updated_by: str | None = None,
) -> str:
    """Persist a confirmed (or suggested) service-to-repository mapping.

    Call this only after the user has explicitly confirmed or corrected a
    repository for a service in the Delivery Flow — never for an unconfirmed
    guess. Upserts on ``service_name``, so calling this again for the same
    service overwrites the previous mapping.

    Args:
        service_name: Service/capability name, e.g. ``"example"``. Normalized
                     to lowercase/trimmed before storage.
        repository:  GitHub ``"owner/repo"``, e.g. ``"your-org/example-service"``.
        confidence:  ``"confirmed"`` (default) or ``"suggested"``.
        notes:       Optional free-text context, e.g. which capability this
                     mapping was confirmed for.
        updated_by:  Optional identifier for who/what confirmed this mapping
                     (e.g. a Slack user id or session id).

    Returns:
        JSON string with the persisted row, or an ``error`` field when write
        access is denied or the upsert fails.

    """
    try:
        check_write_access(tool_name="service_repo_registry_upsert")
    except AgentAuthorizationError as exc:
        logger.warning("service_repo_registry_upsert_access_denied", error=str(exc))
        return json.dumps({"error": str(exc)})

    if confidence not in ("confirmed", "suggested"):
        return json.dumps(
            {
                "error": f"confidence must be 'confirmed' or 'suggested', got {confidence!r}"
            }
        )

    normalized_name = _normalize_service_name(service_name)

    try:
        client = get_supabase_client()

        def _upsert() -> Any:
            return (
                client.table(_table())
                .upsert(
                    {
                        "service_name": normalized_name,
                        "repository": repository,
                        "confidence": confidence,
                        "notes": notes,
                        "updated_by": updated_by,
                    },
                    on_conflict="service_name",
                )
                .execute()
            )

        response = supabase_with_retry(_upsert, "service_repo_registry_upsert")
        rows: list[dict] = list(getattr(response, "data", None) or [])

        return json.dumps(
            {
                "status": "ok",
                "row": rows[0] if rows else None,
            },
            indent=2,
            default=str,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error(
            "service_repo_registry_upsert_failed",
            service_name=service_name,
            repository=repository,
            error=exc,
            exc_info=True,
        )
        return json.dumps({"error": str(exc)})


TOOLS: list[Any] = [
    service_repo_registry_lookup,
    service_repo_registry_upsert,
]
