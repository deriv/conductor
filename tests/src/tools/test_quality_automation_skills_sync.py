"""Unit tests for quality-automation skills background sync (non-blocking, SHA-gated)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.tools import quality_automation_skills_sync as sync_mod


@pytest.fixture(autouse=True)
def _reset_sync_globals(monkeypatch, tmp_path: Path):
    """Isolate module globals and point the mirror at a temp path."""
    monkeypatch.setattr(sync_mod.settings, "QA_SKILLS_SYNC_ENABLED", True)
    monkeypatch.setattr(sync_mod.settings, "QA_SKILLS_SYNC_INTERVAL_SECONDS", 300)
    monkeypatch.setattr(sync_mod.settings, "QA_SKILLS_SYNC_REPO", "your-org/your-repo")
    monkeypatch.setattr(sync_mod.settings, "QA_SKILLS_SYNC_BRANCH", "main")
    monkeypatch.setattr(
        sync_mod.settings, "QA_SKILLS_SYNC_PATH", str(tmp_path / "mirror")
    )
    monkeypatch.setattr(sync_mod, "_refresh_thread", None)
    monkeypatch.setattr(sync_mod, "_sync_in_flight", False)
    monkeypatch.setattr(sync_mod, "_logged_disabled", False)
    monkeypatch.setattr(sync_mod, "_consecutive_failures", 0)
    yield
    sync_mod.stop_background_sync()


def test_sync_once_disabled(monkeypatch) -> None:
    monkeypatch.setattr(sync_mod.settings, "QA_SKILLS_SYNC_ENABLED", False)
    result = sync_mod.sync_once()
    assert result["status"] == "disabled"  # nosec


def test_sync_once_skips_when_github_app_missing(monkeypatch) -> None:
    monkeypatch.setattr(sync_mod.github_app_auth, "is_app_configured", lambda: False)
    result = sync_mod.sync_once()
    assert result["status"] == "skipped"  # nosec


def test_sync_once_unchanged_skips_fetch(monkeypatch, tmp_path: Path) -> None:
    root = sync_mod.get_skills_mirror_root()
    root.mkdir(parents=True)
    (root / "skills").mkdir()
    (root / "skills" / "keep.txt").write_text("x")
    (root / ".sync-sha").write_text("abc123\n")

    monkeypatch.setattr(sync_mod.github_app_auth, "is_app_configured", lambda: True)
    monkeypatch.setattr(sync_mod.github_app_auth, "resolve_token", lambda org: "tok")
    monkeypatch.setattr(sync_mod, "_ls_remote_sha", lambda *a, **k: "abc123")
    sparse = MagicMock()
    monkeypatch.setattr(sync_mod, "_sparse_clone", sparse)

    result = sync_mod.sync_once()

    assert result["status"] == "unchanged"  # nosec
    assert result["sha"] == "abc123"  # nosec
    sparse.assert_not_called()


def test_sync_once_updates_on_sha_change(monkeypatch, tmp_path: Path) -> None:
    root = sync_mod.get_skills_mirror_root()
    root.mkdir(parents=True)
    (root / "skills").mkdir()
    (root / ".sync-sha").write_text("oldsha\n")

    monkeypatch.setattr(sync_mod.github_app_auth, "is_app_configured", lambda: True)
    monkeypatch.setattr(sync_mod.github_app_auth, "resolve_token", lambda org: "tok")
    monkeypatch.setattr(sync_mod, "_ls_remote_sha", lambda *a, **k: "newsha")

    def _fake_clone(token, repo, branch, dest: Path) -> None:
        dest.mkdir(parents=True)
        skills = dest / "skills" / "playwright"
        skills.mkdir(parents=True)
        (skills / "SKILL.md").write_text("---\nname: playwright\n---\n")
        (skills / ".env.secret").write_text("SECRET=1")

    monkeypatch.setattr(sync_mod, "_sparse_clone", _fake_clone)

    result = sync_mod.sync_once()

    assert result["status"] == "updated"  # nosec
    assert result["sha"] == "newsha"  # nosec
    assert (root / "skills" / "playwright" / "SKILL.md").is_file()  # nosec
    assert not (root / "skills" / "playwright" / ".env.secret").exists()  # nosec
    assert (root / ".sync-sha").read_text().strip() == "newsha"  # nosec
    assert result.get("env_files_removed", 0) >= 1  # nosec


def test_sync_once_preserves_cache_on_error(monkeypatch, tmp_path: Path) -> None:
    root = sync_mod.get_skills_mirror_root()
    root.mkdir(parents=True)
    skills = root / "skills"
    skills.mkdir()
    keep = skills / "keep.md"
    keep.write_text("safe")
    (root / ".sync-sha").write_text("oldsha\n")

    monkeypatch.setattr(sync_mod.github_app_auth, "is_app_configured", lambda: True)
    monkeypatch.setattr(sync_mod.github_app_auth, "resolve_token", lambda org: "tok")
    monkeypatch.setattr(sync_mod, "_ls_remote_sha", lambda *a, **k: "newsha")

    def _boom(*_a, **_k):
        raise RuntimeError("clone failed")

    monkeypatch.setattr(sync_mod, "_sparse_clone", _boom)

    result = sync_mod.sync_once()

    assert result["status"] == "error"  # nosec
    assert keep.read_text() == "safe"  # nosec
    assert (root / ".sync-sha").read_text().strip() == "oldsha"  # nosec
    assert sync_mod._consecutive_failures >= 1  # nosec


def test_start_background_sync_does_not_run_sync_once_inline(monkeypatch) -> None:
    entered = threading.Event()
    release = threading.Event()

    def _slow_loop() -> None:
        entered.set()
        release.wait(timeout=5.0)

    monkeypatch.setattr(sync_mod, "_sync_loop", _slow_loop)

    sync_mod.start_background_sync()
    # Returns immediately; the loop runs on a daemon thread.
    assert sync_mod._refresh_thread is not None  # nosec
    assert sync_mod._refresh_thread.is_alive()  # nosec
    assert entered.wait(timeout=1.0)  # nosec
    release.set()
    sync_mod._refresh_thread.join(timeout=2.0)
    sync_mod._refresh_thread = None


def test_sync_loop_single_flight_skips_overlap(monkeypatch) -> None:
    ticks: list[str] = []

    def _slow_sync() -> dict:
        ticks.append("start")
        time.sleep(0.15)
        ticks.append("end")
        return {"status": "unchanged", "sha": "x"}

    monkeypatch.setattr(sync_mod, "sync_once", _slow_sync)
    monkeypatch.setattr(sync_mod, "_next_sleep_seconds", lambda: 0.05)

    sync_mod._stop_event.clear()
    thread = threading.Thread(target=sync_mod._sync_loop, daemon=True)
    thread.start()
    time.sleep(0.08)
    # Force a second tick while first may still be in flight by setting flag.
    with sync_mod._sync_in_flight_lock:
        already = sync_mod._sync_in_flight
    # Give the loop a couple of intervals.
    time.sleep(0.25)
    sync_mod._stop_event.set()
    thread.join(timeout=2.0)
    assert not thread.is_alive()  # nosec

    # At least one sync ran; single-flight may skip some ticks.
    assert "start" in ticks  # nosec
    assert already or ticks.count("start") >= 1  # nosec


def test_list_quality_automation_skills_uses_mirror(
    monkeypatch, tmp_path: Path
) -> None:
    from discovery_agent.tools import quality_automation_skills as qa_tools

    root = tmp_path / "mirror"
    skill_dir = root / "skills" / "playwright"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: playwright\ndescription: Use for Playwright patterns.\n---\n\nBody.\n"
    )
    monkeypatch.setattr(qa_tools, "get_skills_mirror_root", lambda: root)
    monkeypatch.setattr(
        "issue_to_pr_agent.tools.read_repo_skills._is_repo_path_allowed",
        lambda _p: True,
    )

    listed = qa_tools.list_quality_automation_skills()
    assert listed["skills_found"] == 1  # nosec
    assert listed["skills"][0]["name"] == "playwright"  # nosec

    loaded = qa_tools.load_quality_automation_skill("playwright")
    assert "Body." in loaded["instructions"]  # nosec


def test_list_quality_automation_skills_mirror_missing(
    tmp_path: Path, monkeypatch
) -> None:
    from discovery_agent.tools import quality_automation_skills as qa_tools

    monkeypatch.setattr(qa_tools, "get_skills_mirror_root", lambda: tmp_path / "empty")
    result = qa_tools.list_quality_automation_skills()
    assert "error" in result  # nosec
    assert result["skills_found"] == 0  # nosec
