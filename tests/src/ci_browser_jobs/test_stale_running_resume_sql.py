"""Guard: stale running CI jobs with a session are released, not failed."""

from pathlib import Path

_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "supabase"
    / "migrations"
    / "20260909115403_ci_browser_jobs_stale_running_resume.sql"
)


def test_poll_status_interrupts_stale_running_job_with_session() -> None:
    sql = _MIGRATION.read_text(encoding="utf-8")
    assert "ELSIF v_row.status = 'running'" in sql
    assert "status = 'interrupted'" in sql
    assert "session_id IS NOT NULL AND v_row.user_id IS NOT NULL" in sql
    assert "updated_at < now() - interval '60 seconds'" in sql
