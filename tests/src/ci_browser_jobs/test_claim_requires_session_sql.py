"""Guard: claim_next must not adopt interrupted rows with no session."""

from pathlib import Path

_MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "supabase"
    / "migrations"
    / "20260918053600_ci_browser_jobs_claim_requires_session.sql"
)


def test_claim_next_requires_session_ids_for_resume() -> None:
    sql = _MIGRATION.read_text(encoding="utf-8")
    assert "status = 'interrupted'" in sql
    assert "AND session_id IS NOT NULL" in sql
    assert "AND user_id IS NOT NULL" in sql
    assert "Interrupted before a session was saved." in sql
    assert "WHERE status = 'pending'" in sql
    assert "CREATE OR REPLACE FUNCTION public.ci_browser_jobs_poll_status(" in sql
    assert "CREATE OR REPLACE FUNCTION public.ci_browser_jobs_reap_stale(" in sql
    assert sql.count("AND (session_id IS NULL OR user_id IS NULL)") >= 2
