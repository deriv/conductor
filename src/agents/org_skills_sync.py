"""Background sync + hot-reload for pinned org-skills.

Syncs ``skills-lock.json`` skills from ``your-org/org-skills`` into a
writable cache directory (``_DEST_DIR``, under the system tempdir) on a
daemon thread (never blocks the event loop or agent turns) — deployed
containers run with a read-only root filesystem, so synced content cannot be
written back into the image's ``src/agents/skills/`` tree. ``SkillToolset``
loading prefers a synced skill in the cache over the image-baked copy,
falling back to the baked copy when nothing has synced yet (or a given skill
sync failed). After a successful sync, registered :class:`SkillToolset`
instances used by ``spec_agent`` / ``spec_coder_agent`` / ``issue_to_pr_agent`` /
``discovery_agent`` are reloaded in place so subsequent turns see the new
skill text without restarting.
"""

from __future__ import annotations

import atexit
import base64
import json
import os
import tempfile
import threading
from pathlib import Path

import httpx
from google.adk.skills import load_skill_from_dir
from google.adk.tools import skill_toolset

from src.callbacks.background_sync import BackgroundSyncListener
from src.config.settings import settings
from src.github_app.git_credentials import gh_cli_env
from src.logging import get_logger
from src.tools.bundles import _apply_skill_placeholders
from src.utils import github_app_auth
from src.utils.skill_name import is_safe_skill_name as _is_safe_skill_name

logger = get_logger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_LOCK_PATH = _REPO_ROOT / "skills-lock.json"
# Writable sync cache: deployed containers run with a read-only root
# filesystem, so this must live outside `_REPO_ROOT` (see module docstring).
_DEST_DIR = Path(tempfile.gettempdir()) / "conductor-org-skills"

_GH_API_TIMEOUT_SECONDS = 30

_registry_lock = threading.RLock()
_registered: list[
    tuple[skill_toolset.SkillToolset, tuple[tuple[Path, list[str]], ...]]
] = []
_listener: BackgroundSyncListener | None = None
_listener_lock = threading.Lock()


def _load_lock() -> dict:
    if _LOCK_PATH.is_file():
        return json.loads(_LOCK_PATH.read_text(encoding="utf-8"))
    return {}


def _resolve_pin() -> tuple[str, str, list[str], str]:
    """Return ``(repo_slug, ref, skill_names, skills_dir)`` from lock + settings."""
    lock = _load_lock()
    source = (
        (lock.get("source") or "").strip()
        or settings.ORG_SKILLS_GIT_URL
        or "git@github.com:your-org/org-skills.git"
    )
    ref = (lock.get("ref") or "").strip() or settings.ORG_SKILLS_REF or "main"
    skills = list(lock.get("skills") or [])
    if not skills:
        # Union of all agent org-skill allowlists so a single sync covers all consumers.
        skills = list(
            dict.fromkeys(
                [
                    *settings.SPEC_AGENT_ORG_SKILL_NAMES,
                    *settings.SPEC_CODER_ORG_SKILL_NAMES,
                    *settings.DISCOVERY_AGENT_ORG_SKILL_NAMES,
                ]
            )
        )
    skills_dir = (
        (lock.get("skills_dir") or "").strip()
        or settings.ORG_SKILLS_DIR_NAME
        or "skills"
    )
    return _repo_slug(source), ref, skills, skills_dir


def _repo_slug(source: str) -> str:
    cleaned = source.removesuffix(".git")
    if cleaned.startswith("git@"):
        return cleaned.split(":", 1)[1]
    if "github.com/" in cleaned:
        return cleaned.split("github.com/", 1)[1]
    raise ValueError(f"Unsupported org-skills source URL: {source}")


def _decode_github_content(payload: dict) -> str:
    content_b64 = (payload.get("content") or "").replace("\n", "")
    if not content_b64:
        raise ValueError("empty GitHub content")
    return base64.b64decode(content_b64).decode("utf-8")


def _atomic_write_text(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` via temp file + ``os.replace`` (same dir)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            tmp.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _fetch_skill_md(slug: str, skills_dir: str, skill_name: str, ref: str) -> str:
    """Fetch SKILL.md via GitHub App token (preferred) or ``gh`` CLI fallback."""
    path = f"{skills_dir}/{skill_name}/SKILL.md"
    org = slug.split("/", 1)[0]
    token = github_app_auth.resolve_token(org)
    if token:
        url = f"https://api.github.com/repos/{slug}/contents/{path}"
        resp = httpx.get(
            url,
            params={"ref": ref},
            headers={
                "Authorization": f"token {token}",
                "Accept": "application/vnd.github.v3+json",
            },
            timeout=_GH_API_TIMEOUT_SECONDS,
        )
        if resp.status_code == 200:
            return _decode_github_content(resp.json())
        logger.warning(
            "org_skills_github_api_miss",
            skill=skill_name,
            status=resp.status_code,
            ref=ref,
        )

    # Fallback: `gh` CLI. If the App minted a token (contents call above just
    # failed, e.g. transient/rate-limited), authenticate `gh` with that same
    # token so a stale/ambient `GH_TOKEN` in the process env (e.g. a leftover
    # legacy PAT in a k8s secret) can't shadow it and cause a 401. With no
    # App token this relies on `gh` already being authenticated (local/dev).
    import subprocess  # noqa: PLC0415  # nosec B404

    env = os.environ.copy()
    if token:
        env = gh_cli_env(token, env)

    api = f"repos/{slug}/contents/{path}?ref={ref}"
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603 B607 — fixed argv, no shell
            ["gh", "api", api, "--jq", ".content"],
            check=False,
            capture_output=True,
            text=True,
            timeout=_GH_API_TIMEOUT_SECONDS,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"Timed out fetching {path}@{ref} via gh api "
            f"after {_GH_API_TIMEOUT_SECONDS}s"
        ) from exc
    if result.returncode != 0 or not (result.stdout or "").strip():
        raise RuntimeError(
            f"Failed to fetch {path}@{ref} (gh exit {result.returncode}): "
            f"{(result.stderr or '')[:200]}"
        )
    return base64.b64decode(result.stdout.strip()).decode("utf-8")


def sync_org_skills_from_lock() -> list[str]:
    """Write pinned org-skills to the writable ``_DEST_DIR`` cache. Returns synced names.

    Individual skill failures are logged and skipped so one bad skill does not
    abort the rest of the sync.
    """
    slug, ref, skills, skills_dir = _resolve_pin()
    if not skills:
        logger.info("org_skills_sync_skipped_empty_skill_list")
        return []

    _DEST_DIR.mkdir(parents=True, exist_ok=True)
    synced: list[str] = []
    for name in skills:
        if not _is_safe_skill_name(name):
            logger.warning("org_skills_sync_skipped_invalid_name", skill=name)
            continue
        try:
            content = _fetch_skill_md(slug, skills_dir, name, ref)
            out_dir = _DEST_DIR / name
            out_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(out_dir / "SKILL.md", content)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "org_skills_sync_skill_failed",
                skill=name,
                ref=ref,
                error=str(exc),
            )
            continue
        synced.append(name)
        logger.info("org_skills_synced", skill=name, ref=ref)
    return synced


def load_skills_from_sources(
    *sources: tuple[Path, list[str]],
) -> list:
    """Load skill models from disk sources (same rules as tool bundles).

    Prefers a synced copy from the writable ``_DEST_DIR`` cache over the
    caller-supplied (typically image-baked, read-only) ``skills_dir`` when one
    exists for that skill name.
    """
    skills = []
    for skills_dir, skill_names in sources:
        for name in skill_names:
            if not _is_safe_skill_name(name):
                logger.warning("org_skills_load_skipped_invalid_name", skill=name)
                continue
            synced_dir = _DEST_DIR / name
            skill_dir = (
                synced_dir if (synced_dir / "SKILL.md").is_file() else skills_dir / name
            )
            try:
                skills.append(_apply_skill_placeholders(load_skill_from_dir(skill_dir)))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "org_skills_load_failed",
                    skill=name,
                    path=str(skill_dir),
                    error=str(exc),
                )
    return skills


def register_skill_toolset(
    toolset: skill_toolset.SkillToolset,
    *sources: tuple[Path, list[str]],
) -> skill_toolset.SkillToolset:
    """Register a SkillToolset for post-sync in-place reload."""
    with _registry_lock:
        # Replace prior registration for the same toolset object.
        global _registered  # noqa: PLW0603
        _registered = [(ts, src) for ts, src in _registered if ts is not toolset]
        _registered.append((toolset, sources))
    return toolset


def _replace_toolset_skills(toolset: skill_toolset.SkillToolset, skills: list) -> None:
    """Hot-reload skills on a live SkillToolset.

    google-adk exposes no public setter; SkillToolset stores skills in the
    private ``_skills`` dict and nested tools read it via ``_get_skill`` /
    ``_list_skills`` (always through the toolset attribute). Reassign the
    dict reference atomically so concurrent readers never observe an empty
    mid-reload map (unlike clear+update). If ADK renames or retypes
    ``_skills``, fail loudly instead of silently no-op'ing.
    """
    current = getattr(toolset, "_skills", None)
    if not isinstance(current, dict):
        raise AttributeError(
            "SkillToolset._skills is missing or not a dict; "
            "google-adk SkillToolset private API may have changed — "
            "update org_skills_sync._replace_toolset_skills"
        )
    # Atomic dict swap; ListSkillsTool/LoadSkillTool hold the toolset, not the dict.
    toolset._skills = {skill.name: skill for skill in skills}  # noqa: SLF001


def reload_registered_skill_toolsets() -> int:
    """Reload all registered SkillToolsets from disk. Returns reload count."""
    with _registry_lock:
        entries = list(_registered)
    reloaded = 0
    for toolset, sources in entries:
        try:
            skills = load_skills_from_sources(*sources)
            _replace_toolset_skills(toolset, skills)
            reloaded += 1
            logger.info(
                "org_skills_toolset_reloaded",
                skill_count=len(toolset._skills),  # noqa: SLF001
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("org_skills_toolset_reload_failed", error=str(exc))
    return reloaded


def sync_and_reload() -> None:
    """Sync org-skills from the pin, then hot-reload registered toolsets."""
    if not settings.ORG_SKILLS_SYNC_ENABLED:
        logger.info("org_skills_sync_disabled")
        return
    synced = sync_org_skills_from_lock()
    reloaded = reload_registered_skill_toolsets()
    logger.info(
        "org_skills_sync_complete",
        synced_count=len(synced),
        reloaded_toolsets=reloaded,
    )


def start_org_skills_background_sync() -> BackgroundSyncListener | None:
    """Start the daemon syncer (idempotent). Returns the listener or None if disabled."""
    if not settings.ORG_SKILLS_SYNC_ENABLED:
        logger.info("org_skills_background_sync_not_started_disabled")
        return None

    global _listener  # noqa: PLW0603
    with _listener_lock:
        if _listener is not None:
            return _listener
        interval = max(60, int(settings.ORG_SKILLS_SYNC_INTERVAL_SECONDS))
        _listener = BackgroundSyncListener(
            sync_fn=sync_and_reload,
            interval_seconds=interval,
            thread_name="org-skills-sync",
        )
        _listener.start()
        atexit.register(_listener.stop)
        if settings.ORG_SKILLS_SYNC_ON_STARTUP:
            # Non-blocking: wakes the poll thread; sync runs off the main thread.
            _listener.notify_activity()
        logger.info(
            "org_skills_background_sync_started",
            interval_seconds=interval,
            on_startup=settings.ORG_SKILLS_SYNC_ON_STARTUP,
        )
        return _listener


def stop_org_skills_background_sync() -> None:
    """Stop the daemon syncer if running."""
    global _listener  # noqa: PLW0603
    with _listener_lock:
        if _listener is not None:
            _listener.stop()
            _listener = None
