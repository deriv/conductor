"""ADK service registrations for local development.

Loaded automatically by `adk web` when it starts from this directory.
Registers a patched SQLite session service (scheme: patched-sqlite) that
handles the stale-session error gracefully by refreshing the in-memory
timestamp and retrying, instead of raising a ValueError.

Also patches ADK's default local ``.adk/session.db`` factory so plain
``adk web`` (no ``--session_service_uri``) gets the same stale-session
resilience — docker-compose's adk-web command historically omitted the URI.

Usage:
    adk web --session_service_uri=patched-sqlite:// --memory_service_uri=supabase://
    # or plain `adk web` — local storage is patched via services.py load

Default paths and scheme are configurable via ADK_SQLITE_SESSION_DB_PATH and
ADK_MEMORY_SERVICE_SCHEME / ADK_MEMORY_SERVICE_URI in settings.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from google.adk.cli.service_registry import get_service_registry


def _patched_sqlite_factory(uri: str, **kwargs):
    """Factory for PatchedSqliteSessionService.

    URI format: patched-sqlite://<optional-db-path>
      - patched-sqlite://         → uses .adk/session.db (matches adk default)
      - patched-sqlite:///my.db   → uses my.db relative to cwd
    """
    from src.session.patched_sqlite import PatchedSqliteSessionService

    parsed = urlparse(uri)
    # Strip the leading "/" that urlparse puts on the path component.
    db_path = parsed.path.lstrip("/") if parsed.path else ""
    if not db_path:
        from src.config.settings import settings

        db_path = settings.ADK_SQLITE_SESSION_DB_PATH

    kwargs_copy = {k: v for k, v in kwargs.items() if k != "agents_dir"}
    return PatchedSqliteSessionService(db_path=db_path, **kwargs_copy)


get_service_registry().register_session_service(
    "patched-sqlite", _patched_sqlite_factory
)


def _install_patched_local_sqlite() -> None:
    """Replace ADK's default local SqliteSessionService with the patched one.

    Without ``--session_service_uri``, ``adk web`` builds sessions via
    ``create_local_database_session_service`` → plain SqliteSessionService.
    That path never hits the ``patched-sqlite`` registry scheme, so parallel
    tool/state appends raise the stale-session ValueError. Override the
    factory so every local ``.adk/session.db`` uses PatchedSqliteSessionService.
    """
    from google.adk.cli.utils import local_storage
    from google.adk.cli.utils.dot_adk_folder import DotAdkFolder

    from src.session.patched_sqlite import PatchedSqliteSessionService

    def create_local_database_session_service(
        *,
        base_dir: Path | str,
    ):
        manager = DotAdkFolder(base_dir)
        manager.dot_adk_dir.mkdir(parents=True, exist_ok=True)
        return PatchedSqliteSessionService(db_path=str(manager.session_db_path))

    local_storage.create_local_database_session_service = (
        create_local_database_session_service
    )


_install_patched_local_sqlite()


def _supabase_memory_factory(uri: str, **kwargs):
    """Factory for SupabaseMemoryService.

    URI format: supabase://
    Credentials are read from CORE_AUTOMATION_SUPABASE_URL / _API_KEY env vars.
    """
    from src.config.settings import settings
    from src.memory.supabase import SupabaseMemoryService

    _ = uri, kwargs
    url = settings.CORE_AUTOMATION_SUPABASE_URL
    key = settings.CORE_AUTOMATION_SUPABASE_API_KEY
    if not url or not key:
        raise ValueError(
            "CORE_AUTOMATION_SUPABASE_URL and CORE_AUTOMATION_SUPABASE_API_KEY "
            f"are required for {settings.ADK_MEMORY_SERVICE_SCHEME}:// memory service"
        )
    return SupabaseMemoryService(supabase_url=url, supabase_api_key=key)


def _register_memory_service() -> None:
    from src.config.settings import settings

    get_service_registry().register_memory_service(
        settings.ADK_MEMORY_SERVICE_SCHEME, _supabase_memory_factory
    )


_register_memory_service()
