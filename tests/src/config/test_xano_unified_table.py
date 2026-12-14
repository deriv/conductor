"""Checks for the unified xano_files catalog and the generic sync functions."""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_FUNCTIONS = _ROOT / "supabase/functions"
_MIGRATIONS = _ROOT / "supabase/migrations"


def _function_names() -> set[str]:
    return {
        path.name
        for path in _FUNCTIONS.iterdir()
        if path.is_dir() and (path / "index.ts").is_file()
    }


def test_all_xano_kb_tables_default_to_xano_files() -> None:
    settings_src = (_ROOT / "src/config/settings.py").read_text()
    assert '"XANO_SUPABASE_TABLE", "xano_files"' in settings_src
    assert "XANO_SERVICE_REPOS" in settings_src
    assert "XANO_SEARCH_MAX_LIMIT" in settings_src
    # No per-domain Xano settings remain.
    assert not re.search(r"XANO_[A-Z0-9_]+_SEARCH_MAX_LIMIT", settings_src)
    assert not re.search(r"XANO_[A-Z0-9_]+_SUPABASE_TABLE", settings_src)

    assert '"CORE_OPENAPI_SUPABASE_TABLE", "openapi_endpoints"' in settings_src
    assert '"CORE_OPENAPI_SYNC_STATE_TABLE", "openapi_sync_state"' in settings_src


def test_generic_sync_functions_read_sources_from_config() -> None:
    names = _function_names()
    assert {"sync-xano-files", "sync-business-rules"} <= names
    assert "sync-database-schema" not in names
    # Per-service variants were collapsed into the generic functions.
    assert not any(
        name.startswith("sync-xano-") for name in names - {"sync-xano-files"}
    )
    assert not any(name.startswith("sync-database-") for name in names)
    assert not any(
        name.endswith("-business-rules") for name in names - {"sync-business-rules"}
    )

    expected_env = {
        "sync-xano-files": "XANO_SYNC_SOURCES",
        "sync-business-rules": "BUSINESS_RULES_SYNC_SOURCES",
    }
    for name, env_name in expected_env.items():
        index = (_FUNCTIONS / name / "index.ts").read_text()
        assert f'sourcesEnv: "{env_name}"' in index
        assert "your-org" not in index


def test_xano_files_migration_defines_table_and_search_rpc() -> None:
    migration = (_MIGRATIONS / "20260910030805_unify_xano_files.sql").read_text()
    assert "CREATE TABLE IF NOT EXISTS public.xano_files" in migration
    assert "PRIMARY KEY (source_repo, file_name)" in migration
    assert "CREATE OR REPLACE FUNCTION public.search_xano_files(" in migration
    assert "filter_repo   text," in migration
    assert "result_limit  integer," in migration
    assert "result_offset integer" in migration
    assert "filter_repo   text    DEFAULT NULL" not in migration
    # Cron scheduling lives only in the central registrar.
    assert "register_sync_cron_jobs" not in migration
    assert "cron.schedule" not in migration


def test_cron_registrar_and_config_only_reference_existing_functions() -> None:
    names = _function_names()

    registrars = [
        path.name
        for path in sorted(_MIGRATIONS.glob("*.sql"))
        if "CREATE OR REPLACE FUNCTION public.register_sync_cron_jobs()"
        in path.read_text()
    ]
    assert registrars == ["20260722053436_recreate_all_sync_cron_jobs.sql"]

    registrar = (_MIGRATIONS / registrars[0]).read_text()
    assert "SET search_path = ''" in registrar
    assert "FROM vault.decrypted_secrets" in registrar
    jobs = re.findall(r"ARRAY\['([a-z0-9-]+)',\s*'[^']+',\s*'([a-z0-9-]+)'", registrar)
    assert jobs, "registrar job list not found"
    for job_name, function_name in jobs:
        assert function_name in names, (
            f"cron job {job_name} calls missing {function_name}"
        )

    for path in _MIGRATIONS.glob("*.sql"):
        for function_name in re.findall(
            r"/functions/v1/([a-z0-9-]+)", path.read_text()
        ):
            assert function_name in names, f"{path.name} calls missing {function_name}"

    config = (_ROOT / "supabase/config.toml").read_text()
    configured = set(re.findall(r"^\[functions\.([a-z0-9-]+)\]", config, re.MULTILINE))
    assert configured == names


def test_insert_and_search_are_scoped_by_source_repo() -> None:
    """PK (source_repo, file_name) + filter_repo isolate repos from each other."""
    catalog: dict[tuple[str, str], str] = {}

    def upsert(source_repo: str, file_name: str, raw_content: str) -> None:
        catalog[(source_repo, file_name)] = raw_content

    def search(query: str, filter_repo: str | None = None) -> list[tuple[str, str]]:
        return [
            key
            for key, content in catalog.items()
            if (filter_repo is None or key[0] == filter_repo)
            and (query in content or query in key[1])
        ]

    upsert("your-org/your-xano-repo-a", "api/a.xs", "query items verb=GET")
    upsert(
        "your-org/your-xano-repo-b",
        "api/a.xs",
        'query "ads/bookmarks/{ad_id}" verb=DELETE',
    )

    assert len(catalog) == 2
    assert search("ads/bookmarks", "your-org/your-xano-repo-b") == [
        ("your-org/your-xano-repo-b", "api/a.xs")
    ]
    assert search("ads/bookmarks", "your-org/your-xano-repo-a") == []


def test_xano_files_kb_queries_unified_table() -> None:
    from src.tools.xano_files_kb import XANO_SOURCE_REPOS

    assert isinstance(XANO_SOURCE_REPOS, dict)
    kb = (_ROOT / "src/tools/xano_files_kb.py").read_text()
    assert '"filter_repo": repo' in kb
    assert '"result_limit": limit' in kb
    assert '"result_offset": 0' in kb
    assert "XANO_SUPABASE_TABLE" in kb
