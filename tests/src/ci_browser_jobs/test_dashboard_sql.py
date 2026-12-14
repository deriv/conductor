"""Guard: fire-and-forget CI reaps stale jobs without GHA poll_status."""

from pathlib import Path

_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "supabase"
    / "migrations"
    / "20260909140000_ci_browser_jobs_dashboard.sql"
)


def test_dashboard_column_and_reap_stale_rpc_exist() -> None:
    sql = _MIGRATION.read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS dashboard JSONB" in sql
    assert "CREATE OR REPLACE FUNCTION public.ci_browser_jobs_reap_stale(" in sql
    assert "WHERE status = 'pending'" in sql
    assert "THEN 'interrupted'" in sql
    assert "GRANT EXECUTE ON FUNCTION public.ci_browser_jobs_reap_stale" in sql
