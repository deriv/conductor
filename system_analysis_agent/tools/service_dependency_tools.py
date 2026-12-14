"""Agent-callable query tools for the service dependency graph via Supabase.

Provides read-only access to the ``service_dependency_edges`` table which is
populated by the ``sync-service-dependency-graph`` Edge Function.  The Edge
Function parses your service-client definitions file from
your service-auth configuration repo (master branch) and stores one row per
directed edge — each OAuth client-credentials client calling one resource server.

Table columns
-------------
* ``client_name``        — OAuth client name, e.g. ``"PlansServiceClient"``
* ``calling_service``    — Derived service name, e.g. ``"Plans"``
* ``depends_on_service`` — Resource server, e.g. ``"InventoryResourceService"``
* ``allowed_scopes``     — OAuth scopes granted for this dependency
* ``owners``             — Owner email addresses
* ``is_test_client``     — ``true`` when ``Environment: staging`` is set
* ``environment``        — ``NULL`` (all envs) or ``"staging"``
* ``source_sha``         — GitHub commit SHA at last sync
* ``source_branch``      — Always ``"master"`` in production
* ``synced_at``          — Timestamp of last sync

Supabase connection
-------------------
Uses the project-wide ``CORE_AUTOMATION_SUPABASE_URL`` / ``CORE_AUTOMATION_SUPABASE_API_KEY`` settings.
"""

from __future__ import annotations

import json
import random
import time
from typing import Any

from postgrest.exceptions import APIError as PostgRESTAPIError

from src.config.settings import settings
from src.logging import get_logger
from supabase import Client, create_client

logger = get_logger(__name__)

_client: Client | None = None


def _get_client() -> Client:
    """Return (and lazily create) the shared Supabase client."""
    global _client  # noqa: PLW0603
    if _client is None:
        url = settings.CORE_AUTOMATION_SUPABASE_URL
        key = settings.CORE_AUTOMATION_SUPABASE_API_KEY
        if not url:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_URL must be set for service dependency tools."
            )
        if not key:
            raise ValueError(
                "CORE_AUTOMATION_SUPABASE_API_KEY must be set for service dependency tools."
            )
        _client = create_client(url, key)
    return _client


def _with_retry(call: Any, context: str = "") -> Any:
    """Retry ``call`` with exponential back-off on transient Supabase errors."""
    max_retries = settings.SUPABASE_MAX_RETRIES
    backoff_base = settings.SUPABASE_BACKOFF_BASE
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return call()
        except PostgRESTAPIError as exc:
            if exc.code and str(exc.code).startswith("4"):
                raise  # 4xx are caller errors — do not retry
            last_error = exc
        except OSError as exc:
            last_error = exc
        if attempt < max_retries:
            jitter = random.uniform(0, backoff_base)  # nosec B311
            time.sleep(backoff_base * (2**attempt) + jitter)
    raise RuntimeError(
        f"Supabase call failed after {max_retries + 1} attempts [{context}]: {last_error}"
    ) from last_error


def _table() -> str:
    """Return the configured service dependency graph table name."""
    return settings.SERVICE_DEPENDENCY_GRAPH_SUPABASE_TABLE


# ---------------------------------------------------------------------------
# Agent-callable tools
# ---------------------------------------------------------------------------


def service_dependency_find(
    calling_service: str | None = None,
    depends_on_service: str | None = None,
    include_test_clients: bool = False,
    limit: int = 20,
) -> str:
    """Find service dependency edges by filtering on service names.

    Performs direct column-based filtering on the ``service_dependency_edges``
    table.  Both filters are optional and use case-insensitive substring
    matching (ILIKE), so partial names work.

    Examples:
      - ``service_dependency_find(calling_service="Plans")``
        → all services Plans depends on
      - ``service_dependency_find(depends_on_service="Inventory")``
        → all services that depend on Inventory
      - ``service_dependency_find(calling_service="Orders", depends_on_service="Inventory")``
        → whether Orders depends on Inventory and with which scopes
      - ``service_dependency_find()``
        → all production edges (up to ``limit``)

    Args:
        calling_service:   Partial or full name of the calling service,
                           e.g. ``"Plans"``, ``"Orders"``, ``"Notifications"``.
        depends_on_service: Partial or full name of the resource server,
                            e.g. ``"Inventory"``, ``"Catalog"``, ``"Notifications"``.
        include_test_clients: When ``True``, also return edges from clients
                              marked ``is_test_client = true``
                              (``Environment: staging`` in the YAML).
        limit:             Maximum number of edges to return (capped at
                           ``SERVICE_DEPENDENCY_GRAPH_SEARCH_MAX_LIMIT``).

    Returns:
        JSON string with ``count``, ``edges`` (each with ``client_name``,
        ``calling_service``, ``depends_on_service``, ``allowed_scopes``,
        ``owners``, ``is_test_client``, ``environment``), and applied
        ``filters``.

    """
    limit = min(max(1, limit), settings.SERVICE_DEPENDENCY_GRAPH_SEARCH_MAX_LIMIT)

    try:
        client = _get_client()

        def _fetch() -> Any:
            query = (
                client.table(_table())
                .select(
                    "client_name, calling_service, depends_on_service, "
                    "allowed_scopes, owners, is_test_client, environment"
                )
                .order("calling_service")
                .order("depends_on_service")
                .limit(limit)
            )
            if calling_service:
                query = query.ilike("calling_service", f"%{calling_service}%")
            if depends_on_service:
                query = query.ilike("depends_on_service", f"%{depends_on_service}%")
            if not include_test_clients:
                query = query.eq("is_test_client", False)
            return query.execute()

        response = _with_retry(_fetch, "service_dependency_find")
        rows: list[dict] = list(getattr(response, "data", None) or [])

        return json.dumps(
            {
                "filters": {
                    "calling_service": calling_service,
                    "depends_on_service": depends_on_service,
                    "include_test_clients": include_test_clients,
                },
                "count": len(rows),
                "limit": limit,
                "edges": rows,
            },
            indent=2,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error("service_dependency_find_failed", error=exc, exc_info=True)
        return json.dumps(
            {
                "error": str(exc),
                "filters": {
                    "calling_service": calling_service,
                    "depends_on_service": depends_on_service,
                },
                "count": 0,
                "edges": [],
            }
        )


def service_dependency_get_dependencies(
    service_name: str,
    include_test_clients: bool = False,
) -> str:
    """Get all resource servers that the given service depends on.

    Calls the ``get_service_dependencies`` Postgres RPC which performs an
    ILIKE match on ``calling_service``, so partial names work.

    Use this to answer questions like:
      - "What does the Plans service call?"
      - "Which services does Notifications depend on?"
      - "What scopes does Orders have on Inventory?"

    Args:
        service_name:        Partial or full calling service name,
                             e.g. ``"Plans"``, ``"Orders"``, ``"Notifications"``.
        include_test_clients: When ``True``, include edges from test/staging
                             clients (``is_test_client = true``).

    Returns:
        JSON string with ``service_name``, ``count``, and ``dependencies``
        (each with ``depends_on_service``, ``allowed_scopes``, ``owners``,
        ``client_name``, ``is_test_client``).

    """
    try:
        client = _get_client()

        def _rpc() -> Any:
            return client.rpc(
                "get_service_dependencies",
                {
                    "p_service_name": service_name,
                    "p_include_test_clients": include_test_clients,
                },
            ).execute()

        response = _with_retry(_rpc, "service_dependency_get_dependencies")
        rows: list[dict] = list(getattr(response, "data", None) or [])

        return json.dumps(
            {
                "service_name": service_name,
                "include_test_clients": include_test_clients,
                "count": len(rows),
                "dependencies": rows,
                "tip": (
                    "Use service_dependency_get_dependents(service_name) to find "
                    "which services call this service instead."
                ),
            },
            indent=2,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error(
            "service_dependency_get_dependencies_failed",
            service_name=service_name,
            error=exc,
            exc_info=True,
        )
        return json.dumps(
            {
                "error": str(exc),
                "service_name": service_name,
                "count": 0,
                "dependencies": [],
            }
        )


def service_dependency_get_dependents(
    service_name: str,
    include_test_clients: bool = False,
) -> str:
    """Get all services (clients) that depend on the given resource server.

    Calls the ``get_service_dependents`` Postgres RPC which performs an
    ILIKE match on ``depends_on_service``, so partial names work.

    Use this to answer questions like:
      - "Who calls the Inventory service?"
      - "Which services depend on Catalog?"
      - "What clients are granted scopes on Notifications?"

    Args:
        service_name:        Partial or full resource server name,
                             e.g. ``"Inventory"``, ``"Catalog"``, ``"Notifications"``.
        include_test_clients: When ``True``, include edges from test/staging
                             clients (``is_test_client = true``).

    Returns:
        JSON string with ``service_name``, ``count``, and ``dependents``
        (each with ``calling_service``, ``client_name``, ``allowed_scopes``,
        ``owners``, ``is_test_client``).

    """
    try:
        client = _get_client()

        def _rpc() -> Any:
            return client.rpc(
                "get_service_dependents",
                {
                    "p_service_name": service_name,
                    "p_include_test_clients": include_test_clients,
                },
            ).execute()

        response = _with_retry(_rpc, "service_dependency_get_dependents")
        rows: list[dict] = list(getattr(response, "data", None) or [])

        return json.dumps(
            {
                "service_name": service_name,
                "include_test_clients": include_test_clients,
                "count": len(rows),
                "dependents": rows,
                "tip": (
                    "Use service_dependency_get_dependencies(service_name) to find "
                    "what this service calls instead."
                ),
            },
            indent=2,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error(
            "service_dependency_get_dependents_failed",
            service_name=service_name,
            error=exc,
            exc_info=True,
        )
        return json.dumps(
            {
                "error": str(exc),
                "service_name": service_name,
                "count": 0,
                "dependents": [],
            }
        )


def service_dependency_stats() -> str:
    """Return summary statistics for the service dependency graph.

    Shows total edge count, the number of distinct calling services, and the
    number of distinct resource servers.  Call this first to verify the graph
    is populated before running other queries.

    Returns:
        JSON string with ``total_edges``, ``unique_calling_services``,
        ``unique_depended_on_services``, ``production_edges``,
        ``test_client_edges``, ``table``, and ``status``
        (``"ok"`` when populated, ``"empty"`` otherwise).

    """
    try:
        from postgrest.types import CountMethod  # noqa: PLC0415

        client = _get_client()

        total_resp = _with_retry(
            lambda: (
                client.table(_table())
                .select("client_name", count=CountMethod.exact)
                .limit(1)
                .execute()
            ),
            "service_dependency_stats_total",
        )
        total = int(getattr(total_resp, "count", None) or 0)

        prod_resp = _with_retry(
            lambda: (
                client.table(_table())
                .select("client_name", count=CountMethod.exact)
                .eq("is_test_client", False)
                .limit(1)
                .execute()
            ),
            "service_dependency_stats_prod",
        )
        prod_count = int(getattr(prod_resp, "count", None) or 0)

        calling_resp = _with_retry(
            lambda: client.table(_table()).select("calling_service").execute(),
            "service_dependency_stats_calling",
        )
        calling_rows: list[dict] = list(getattr(calling_resp, "data", None) or [])
        unique_calling = len(
            {r["calling_service"] for r in calling_rows if r.get("calling_service")}
        )

        dep_resp = _with_retry(
            lambda: client.table(_table()).select("depends_on_service").execute(),
            "service_dependency_stats_dep",
        )
        dep_rows: list[dict] = list(getattr(dep_resp, "data", None) or [])
        unique_dep = len(
            {r["depends_on_service"] for r in dep_rows if r.get("depends_on_service")}
        )

        return json.dumps(
            {
                "total_edges": total,
                "production_edges": prod_count,
                "test_client_edges": total - prod_count,
                "unique_calling_services": unique_calling,
                "unique_depended_on_services": unique_dep,
                "storage_backend": "supabase",
                "table": _table(),
                "status": "ok" if total > 0 else "empty",
            },
            indent=2,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error("service_dependency_stats_failed", error=exc, exc_info=True)
        return json.dumps({"error": str(exc)})


TOOLS: list[Any] = [
    service_dependency_find,
    service_dependency_get_dependencies,
    service_dependency_get_dependents,
    service_dependency_stats,
]
