"""Guard: live thinking lives on ci_browser_jobs.progress, not dashboard JSON."""

from pathlib import Path

_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "supabase"
    / "migrations"
    / "20260918025202_ci_browser_jobs_progress.sql"
)


def test_progress_column_is_separate_from_dashboard() -> None:
    sql = _MIGRATION.read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS progress JSONB" in sql
    assert "dashboard" not in sql.split("progress", 1)[-1]
