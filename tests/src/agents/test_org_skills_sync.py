"""Tests for org-skills background sync + SkillToolset hot-reload."""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from google.adk.tools import skill_toolset

from src.agents import org_skills_sync as oss
from src.config.settings import settings


def test_register_and_reload_updates_toolset_in_place(
    tmp_path: Path, monkeypatch
) -> None:
    skill_dir = tmp_path / "engineering-philosophy"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: engineering-philosophy\ndescription: v1\n---\n\n# v1\n",
        encoding="utf-8",
    )
    sources = ((tmp_path, ["engineering-philosophy"]),)
    toolset = skill_toolset.SkillToolset(skills=oss.load_skills_from_sources(*sources))
    assert "v1" in toolset._skills["engineering-philosophy"].description  # noqa: SLF001

    oss.register_skill_toolset(toolset, *sources)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: engineering-philosophy\ndescription: v2-reloaded\n---\n\n# v2\n",
        encoding="utf-8",
    )

    count = oss.reload_registered_skill_toolsets()
    assert count >= 1
    assert "v2-reloaded" in toolset._skills["engineering-philosophy"].description  # noqa: SLF001


def test_replace_toolset_skills_never_observed_empty_from_other_thread(
    tmp_path: Path,
) -> None:
    """Atomic dict reassignment must not leave a mid-reload empty _skills map."""
    skill_dir = tmp_path / "engineering-philosophy"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: engineering-philosophy\ndescription: v1\n---\n\n# v1\n",
        encoding="utf-8",
    )
    skills_a = oss.load_skills_from_sources((tmp_path, ["engineering-philosophy"]))
    (skill_dir / "SKILL.md").write_text(
        "---\nname: engineering-philosophy\ndescription: v2\n---\n\n# v2\n",
        encoding="utf-8",
    )
    skills_b = oss.load_skills_from_sources((tmp_path, ["engineering-philosophy"]))
    toolset = skill_toolset.SkillToolset(skills=skills_a)
    assert toolset._skills  # noqa: SLF001

    seen_empty = threading.Event()
    stop = threading.Event()
    ready = threading.Event()

    def _reader() -> None:
        ready.set()
        while not stop.is_set():
            # Read the attribute each time (same path as ListSkillsTool / LoadSkillTool).
            snapshot = toolset._skills  # noqa: SLF001
            if len(snapshot) == 0:
                seen_empty.set()
                return

    reader = threading.Thread(target=_reader, name="skills-reader", daemon=True)
    reader.start()
    assert ready.wait(timeout=5.0)
    try:
        for i in range(5000):
            oss._replace_toolset_skills(toolset, skills_a if i % 2 == 0 else skills_b)
            if seen_empty.is_set():
                break
    finally:
        stop.set()
        reader.join(timeout=5.0)

    assert not seen_empty.is_set(), "toolset._skills was observed empty mid-reload"
    assert "engineering-philosophy" in toolset._skills  # noqa: SLF001


def test_reload_registered_skill_toolsets_concurrent_lookup_never_missing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Reader using SkillToolset._get_skill must never miss during concurrent reload."""
    skill_name = "engineering-philosophy"
    skill_dir = tmp_path / skill_name
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: engineering-philosophy\ndescription: v1\n---\n\n# v1\n",
        encoding="utf-8",
    )
    skills_a = oss.load_skills_from_sources((tmp_path, [skill_name]))
    (skill_dir / "SKILL.md").write_text(
        "---\nname: engineering-philosophy\ndescription: v2\n---\n\n# v2\n",
        encoding="utf-8",
    )
    skills_b = oss.load_skills_from_sources((tmp_path, [skill_name]))

    sources = ((tmp_path, [skill_name]),)
    toolset = skill_toolset.SkillToolset(skills=skills_a)
    # Isolate registry so this test does not reload stale toolsets from peers.
    monkeypatch.setattr(oss, "_registered", [])
    oss.register_skill_toolset(toolset, *sources)

    # Fast alternating loads — exercise reload→replace without disk I/O per loop.
    flip = {"n": 0}

    def _fast_load(*_sources):  # noqa: ANN001
        flip["n"] += 1
        return skills_a if flip["n"] % 2 else skills_b

    monkeypatch.setattr(oss, "load_skills_from_sources", _fast_load)

    seen_missing = threading.Event()
    stop = threading.Event()
    ready = threading.Event()
    lookup_count = 0
    lookup_lock = threading.Lock()

    def _reader() -> None:
        nonlocal lookup_count
        ready.set()
        while not stop.is_set():
            # Same path LoadSkillTool / ListSkillsTool use against a live toolset.
            skill = toolset._get_skill(skill_name)  # noqa: SLF001
            listed = toolset._list_skills()  # noqa: SLF001
            with lookup_lock:
                lookup_count += 1
            if (
                skill is None
                or not listed
                or skill_name not in {s.name for s in listed}
            ):
                seen_missing.set()
                return

    reader = threading.Thread(target=_reader, name="skills-lookup-reader", daemon=True)
    reader.start()
    assert ready.wait(timeout=5.0)
    try:
        for _ in range(2000):
            assert oss.reload_registered_skill_toolsets() == 1
            if seen_missing.is_set():
                break
    finally:
        stop.set()
        reader.join(timeout=5.0)

    with lookup_lock:
        assert lookup_count > 0
    assert not seen_missing.is_set(), (
        "SkillToolset lookup returned empty/missing during reload_registered_skill_toolsets"
    )
    assert toolset._get_skill(skill_name) is not None  # noqa: SLF001


def test_sync_and_reload_skips_when_disabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ORG_SKILLS_SYNC_ENABLED", False)
    with patch.object(oss, "sync_org_skills_from_lock") as sync:
        oss.sync_and_reload()
    sync.assert_not_called()


def test_start_org_skills_background_sync_is_non_blocking(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ORG_SKILLS_SYNC_ENABLED", True)
    monkeypatch.setattr(settings, "ORG_SKILLS_SYNC_INTERVAL_SECONDS", 3600)
    monkeypatch.setattr(settings, "ORG_SKILLS_SYNC_ON_STARTUP", True)

    started = MagicMock()
    notified = MagicMock()

    class FakeListener:
        def __init__(self, sync_fn, interval_seconds, thread_name):  # noqa: ANN001
            self.sync_fn = sync_fn
            self.interval_seconds = interval_seconds
            self.thread_name = thread_name

        def start(self) -> None:
            started()

        def notify_activity(self) -> None:
            notified()

        def stop(self) -> None:
            return None

    monkeypatch.setattr(oss, "BackgroundSyncListener", FakeListener)
    monkeypatch.setattr(oss, "_listener", None)

    listener = oss.start_org_skills_background_sync()
    assert listener is not None
    started.assert_called_once()
    notified.assert_called_once()  # on_startup wakes poll thread; sync stays off main thread
    assert listener.interval_seconds == 3600

    oss.stop_org_skills_background_sync()


def test_sync_org_skills_writes_files(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(oss, "_DEST_DIR", tmp_path)
    monkeypatch.setattr(
        oss,
        "_resolve_pin",
        lambda: ("your-org/org-skills", "v0.1.0", ["feature-verification"], "skills"),
    )
    monkeypatch.setattr(
        oss,
        "_fetch_skill_md",
        lambda *_a,
        **_k: "---\nname: feature-verification\ndescription: synced\n---\n\n# ok\n",
    )
    synced = oss.sync_org_skills_from_lock()
    assert synced == ["feature-verification"]
    assert (tmp_path / "feature-verification" / "SKILL.md").is_file()


def test_fetch_skill_md_gh_timeout_raises_runtime_error(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.utils.github_app_auth.resolve_token",
        lambda *_a, **_k: None,
    )

    def _hang(*_a, **_k):  # noqa: ANN001
        raise subprocess.TimeoutExpired(
            cmd=["gh", "api"], timeout=oss._GH_API_TIMEOUT_SECONDS
        )

    with patch("subprocess.run", side_effect=_hang) as run:
        with pytest.raises(RuntimeError, match="Timed out fetching"):
            oss._fetch_skill_md(
                "your-org/org-skills", "skills", "feature-verification", "v0.1.0"
            )
    assert run.call_args.kwargs.get("timeout") == oss._GH_API_TIMEOUT_SECONDS


def test_fetch_skill_md_gh_fallback_uses_app_token_over_stale_env(
    monkeypatch,
) -> None:
    """The App token (when minted) must win over a stale ambient GH_TOKEN.

    Regression test: previously the `gh` fallback inherited the bare process
    env, so a leftover/expired `GH_TOKEN` (e.g. a legacy PAT still sitting in
    a k8s secret) would shadow a successfully-minted App token and produce a
    401 even though auth was actually available.
    """
    monkeypatch.setenv("GH_TOKEN", "stale-pat")
    monkeypatch.setattr(
        "src.utils.github_app_auth.resolve_token",
        lambda *_a, **_k: "fresh-app-token",
    )

    class _FakeResponse:
        status_code = 404  # force fallthrough to the gh CLI fallback

        def json(self):  # noqa: ANN001, ANN201
            return {}

    monkeypatch.setattr("httpx.get", lambda *_a, **_k: _FakeResponse())

    fake_result = MagicMock(returncode=0, stdout="ZW5jb2RlZA==\n", stderr="")
    with patch("subprocess.run", return_value=fake_result) as run:
        content = oss._fetch_skill_md(
            "your-org/org-skills", "skills", "feature-verification", "v0.1.0"
        )
    assert content == "encoded"
    env = run.call_args.kwargs.get("env")
    assert env is not None
    assert env["GH_TOKEN"] == "fresh-app-token"
    assert env["GITHUB_TOKEN"] == "fresh-app-token"


def test_replace_toolset_skills_guards_missing_private_api() -> None:
    """Fail loudly if google-adk renames/removes SkillToolset._skills."""
    fake = MagicMock(spec=[])  # no _skills attribute
    with pytest.raises(AttributeError, match="SkillToolset._skills"):
        oss._replace_toolset_skills(fake, [])


def test_sync_skips_failed_skill_and_continues(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(oss, "_DEST_DIR", tmp_path)
    monkeypatch.setattr(
        oss,
        "_resolve_pin",
        lambda: (
            "your-org/org-skills",
            "v0.1.0",
            ["good-skill", "bad-skill"],
            "skills",
        ),
    )

    def _fetch(_slug, _skills_dir, name, _ref):  # noqa: ANN001
        if name == "bad-skill":
            raise RuntimeError("fetch failed")
        return f"---\nname: {name}\ndescription: ok\n---\n\n# ok\n"

    monkeypatch.setattr(oss, "_fetch_skill_md", _fetch)
    synced = oss.sync_org_skills_from_lock()
    assert synced == ["good-skill"]
    assert (tmp_path / "good-skill" / "SKILL.md").is_file()
    assert not (tmp_path / "bad-skill").exists()


def test_sync_and_reload_reloads_after_partial_sync_failure(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "ORG_SKILLS_SYNC_ENABLED", True)
    monkeypatch.setattr(oss, "_DEST_DIR", tmp_path)
    monkeypatch.setattr(
        oss,
        "_resolve_pin",
        lambda: (
            "your-org/org-skills",
            "v0.1.0",
            ["good-skill", "bad-skill"],
            "skills",
        ),
    )

    def _fetch(_slug, _skills_dir, name, _ref):  # noqa: ANN001
        if name == "bad-skill":
            raise RuntimeError("fetch failed")
        return f"---\nname: {name}\ndescription: ok\n---\n\n# ok\n"

    monkeypatch.setattr(oss, "_fetch_skill_md", _fetch)
    reload = MagicMock(return_value=1)
    monkeypatch.setattr(oss, "reload_registered_skill_toolsets", reload)

    oss.sync_and_reload()

    reload.assert_called_once()
    assert (tmp_path / "good-skill" / "SKILL.md").is_file()


def test_sync_skips_invalid_skill_name(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(oss, "_DEST_DIR", tmp_path)
    monkeypatch.setattr(
        oss,
        "_resolve_pin",
        lambda: (
            "your-org/org-skills",
            "v0.1.0",
            ["../etc/passwd", "good-skill"],
            "skills",
        ),
    )
    fetch = MagicMock(
        return_value="---\nname: good-skill\ndescription: ok\n---\n\n# ok\n"
    )
    monkeypatch.setattr(oss, "_fetch_skill_md", fetch)

    synced = oss.sync_org_skills_from_lock()
    assert synced == ["good-skill"]
    fetch.assert_called_once()
    assert fetch.call_args.args[2] == "good-skill"
    # Invalid name must not create a path under DEST_DIR.
    assert [p.name for p in tmp_path.iterdir()] == ["good-skill"]
