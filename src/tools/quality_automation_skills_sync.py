"""Background sync of quality-automation ``skills/`` into a local mirror.

Rate-limit safe: each tick only runs ``git ls-remote``; a sparse shallow fetch
happens only when the remote branch SHA differs from ``.sync-sha``. The loop
runs on a daemon thread so the asyncio event loop is never involved.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess  # nosec B404
import tempfile
import threading
from pathlib import Path
from typing import Any

from src.config.settings import settings
from src.logging import get_logger
from src.utils import github_app_auth

logger = get_logger(__name__)

_ASKPASS_TOKEN_ENV = "GIT_ASKPASS_TOKEN"  # nosec B105 - env var name, not a credential
_ASKPASS_SCRIPT = """#!/bin/sh
case "$1" in
    Username*) echo "x-access-token" ;;
    *) echo "$GIT_ASKPASS_TOKEN" ;;
esac
"""

_SYNC_SHA_FILENAME = ".sync-sha"
_SKILLS_DIRNAME = "skills"
# Full path so bandit B607 does not flag a bare "git" argv[0].
_GIT_EXECUTABLE: str = shutil.which("git") or "git"

_BACKOFF_BASE_SECONDS = 60
_BACKOFF_MAX_SECONDS = 30 * 60

_refresh_thread: threading.Thread | None = None
_stop_event = threading.Event()
_sync_in_flight = False
_sync_in_flight_lock = threading.Lock()
_logged_disabled = False
_consecutive_failures = 0


def get_skills_mirror_root() -> Path:
    """Return the absolute path of the local quality-automation skills mirror."""
    return Path(settings.QA_SKILLS_SYNC_PATH).expanduser().resolve()


def _read_sync_sha(root: Path) -> str | None:
    sha_file = root / _SYNC_SHA_FILENAME
    if not sha_file.is_file():
        return None
    try:
        return sha_file.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _write_sync_sha(root: Path, sha: str) -> None:
    (root / _SYNC_SHA_FILENAME).write_text(sha + "\n", encoding="utf-8")


def _repo_clone_url(repo: str) -> str:
    return f"https://github.com/{repo}.git"


def _org_from_repo(repo: str) -> str:
    return repo.split("/", 1)[0]


def _git_env(token: str, askpass_path: str) -> dict[str, str]:
    return {
        **os.environ,
        "GIT_ASKPASS": askpass_path,
        _ASKPASS_TOKEN_ENV: token,
        "GIT_TERMINAL_PROMPT": "0",
    }


def _run_git(
    args: list[str],
    *,
    cwd: str | None,
    env: dict[str, str],
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    # Clear any local credential helper so GIT_ASKPASS is what git uses.
    return subprocess.run(  # noqa: S603 # nosec B603 - fixed argv, no shell
        [_GIT_EXECUTABLE, "-c", "credential.helper=", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _with_askpass(token: str, fn: Any) -> Any:
    """Run *fn(env)* with a temporary GIT_ASKPASS script owning *token*."""
    fd, askpass_path = tempfile.mkstemp(prefix="qa-skills-askpass-", suffix=".sh")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(_ASKPASS_SCRIPT)
        os.chmod(askpass_path, stat.S_IRWXU)
        return fn(_git_env(token, askpass_path))
    finally:
        try:
            os.remove(askpass_path)
        except OSError:
            pass


def _ls_remote_sha(token: str, repo: str, branch: str) -> str:
    url = _repo_clone_url(repo)
    ref = f"refs/heads/{branch}"

    def _run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return _run_git(
            ["ls-remote", url, ref],
            cwd=None,
            env=env,
            timeout=60,
        )

    result = _with_askpass(token, _run)
    if result.returncode != 0:
        raise RuntimeError(
            f"git ls-remote failed ({result.returncode}): "
            f"{(result.stderr or result.stdout or '').strip()[:300]}"
        )
    for line in (result.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == ref:
            return parts[0].strip()
    raise RuntimeError(f"Branch ref not found via ls-remote: {ref}")


def _scrub_env_files(skills_dir: Path) -> int:
    """Remove ``.env*`` files under *skills_dir*. Returns count removed."""
    removed = 0
    if not skills_dir.is_dir():
        return removed
    for path in skills_dir.rglob(".env*"):
        if path.is_file() or path.is_symlink():
            try:
                path.unlink()
                removed += 1
            except OSError as exc:
                logger.warning(
                    "qa_skills_sync_env_scrub_failed",
                    path=str(path),
                    error=str(exc),
                )
    return removed


def _sparse_clone(
    token: str,
    repo: str,
    branch: str,
    dest: Path,
) -> None:
    """Shallow sparse-clone *repo* into *dest* with only ``skills/`` checked out."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=False)
    url = _repo_clone_url(repo)

    def _run(env: dict[str, str]) -> None:
        clone = _run_git(
            [
                "clone",
                "--filter=blob:none",
                "--sparse",
                "--depth",
                "1",
                "--branch",
                branch,
                url,
                str(dest),
            ],
            cwd=None,
            env=env,
            timeout=180,
        )
        if clone.returncode != 0:
            raise RuntimeError(
                f"git clone failed ({clone.returncode}): "
                f"{(clone.stderr or clone.stdout or '').strip()[:300]}"
            )
        sparse = _run_git(
            ["sparse-checkout", "set", _SKILLS_DIRNAME],
            cwd=str(dest),
            env=env,
            timeout=60,
        )
        if sparse.returncode != 0:
            raise RuntimeError(
                f"git sparse-checkout failed ({sparse.returncode}): "
                f"{(sparse.stderr or sparse.stdout or '').strip()[:300]}"
            )

    _with_askpass(token, _run)


def _atomic_replace_skills(live_root: Path, staging_root: Path) -> None:
    """Promote ``staging_root/skills`` into ``live_root/skills`` without a half-tree.

    Stages into ``.skills.new``, swaps the live tree, then removes the backup.
    Readers either see the previous complete tree or the new one — never a
    mid-copy directory.
    """
    live_skills = live_root / _SKILLS_DIRNAME
    staging_skills = staging_root / _SKILLS_DIRNAME
    if not staging_skills.is_dir():
        raise RuntimeError(
            f"Sparse clone missing {_SKILLS_DIRNAME}/ — nothing to promote"
        )

    live_root.mkdir(parents=True, exist_ok=True)
    promoted = live_root / f".{_SKILLS_DIRNAME}.new"
    backup = live_root / f".{_SKILLS_DIRNAME}.bak"
    for path in (promoted, backup):
        if path.exists():
            shutil.rmtree(path)

    try:
        staging_skills.rename(promoted)
    except OSError:
        shutil.copytree(staging_skills, promoted)

    if live_skills.exists():
        live_skills.rename(backup)
    try:
        promoted.rename(live_skills)
    except OSError:
        if backup.exists() and not live_skills.exists():
            backup.rename(live_skills)
        raise

    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)


def sync_once() -> dict[str, Any]:
    """Run one SHA-gated skills sync. Safe to call from a worker thread.

    Returns a status dict. Never raises to the caller for expected skip paths;
    unexpected failures are returned as ``status=error``.
    """
    global _logged_disabled, _consecutive_failures  # noqa: PLW0603

    if not settings.QA_SKILLS_SYNC_ENABLED:
        if not _logged_disabled:
            logger.info("qa_skills_sync_disabled")
            _logged_disabled = True
        return {"status": "disabled"}

    repo = (settings.QA_SKILLS_SYNC_REPO or settings.QUALITY_AUTOMATION_REPO).strip()
    branch = settings.QA_SKILLS_SYNC_BRANCH.strip() or "main"
    if "/" not in repo:
        return {
            "status": "error",
            "error": f"Invalid repo (expected owner/repo): {repo}",
        }

    if not github_app_auth.is_app_configured():
        if not _logged_disabled:
            logger.info("qa_skills_sync_skipped_no_github_app")
            _logged_disabled = True
        return {"status": "skipped", "reason": "github_app_not_configured"}

    token = github_app_auth.resolve_token(_org_from_repo(repo))
    if not token:
        _consecutive_failures += 1
        return {
            "status": "error",
            "error": "Failed to mint GitHub App installation token",
        }

    live_root = get_skills_mirror_root()
    try:
        remote_sha = _ls_remote_sha(token, repo, branch)
    except Exception as exc:  # noqa: BLE001
        _consecutive_failures += 1
        logger.warning("qa_skills_sync_ls_remote_failed", error=str(exc))
        return {"status": "error", "error": str(exc)}

    current_sha = _read_sync_sha(live_root)
    skills_dir = live_root / _SKILLS_DIRNAME
    if current_sha == remote_sha and skills_dir.is_dir():
        _consecutive_failures = 0
        return {
            "status": "unchanged",
            "sha": remote_sha,
            "path": str(live_root),
        }

    staging = live_root.parent / f".{live_root.name}.staging"
    try:
        _sparse_clone(token, repo, branch, staging)
        scrubbed = _scrub_env_files(staging / _SKILLS_DIRNAME)
        _atomic_replace_skills(live_root, staging)
        _write_sync_sha(live_root, remote_sha)
        _consecutive_failures = 0
        logger.info(
            "qa_skills_sync_updated",
            sha=remote_sha[:12],
            path=str(live_root),
            env_files_removed=scrubbed,
        )
        return {
            "status": "updated",
            "sha": remote_sha,
            "path": str(live_root),
            "env_files_removed": scrubbed,
        }
    except Exception as exc:  # noqa: BLE001
        _consecutive_failures += 1
        logger.warning(
            "qa_skills_sync_update_failed",
            error=str(exc),
            failures=_consecutive_failures,
        )
        return {"status": "error", "error": str(exc), "sha": remote_sha}
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def _next_sleep_seconds() -> float:
    interval = max(30, int(settings.QA_SKILLS_SYNC_INTERVAL_SECONDS))
    if _consecutive_failures <= 0:
        return float(interval)
    backoff = min(
        _BACKOFF_BASE_SECONDS * (2 ** (_consecutive_failures - 1)),
        _BACKOFF_MAX_SECONDS,
    )
    return float(max(interval, backoff))


def _sync_loop() -> None:
    """Background loop: sync_once with single-flight + interruptible backoff."""
    global _sync_in_flight  # noqa: PLW0603

    logger.info(
        "qa_skills_sync_loop_started",
        interval_seconds=settings.QA_SKILLS_SYNC_INTERVAL_SECONDS,
        path=str(get_skills_mirror_root()),
    )
    while not _stop_event.is_set():
        try:
            with _sync_in_flight_lock:
                if _sync_in_flight:
                    logger.info("qa_skills_sync_tick_skipped_in_flight")
                    acquired = False
                else:
                    _sync_in_flight = True
                    acquired = True

            if acquired:
                try:
                    result = sync_once()
                    logger.info(
                        "qa_skills_sync_tick",
                        status=result.get("status"),
                        sha=(result.get("sha") or "")[:12] or None,
                    )
                finally:
                    with _sync_in_flight_lock:
                        _sync_in_flight = False
        except Exception as exc:  # noqa: BLE001
            logger.warning("qa_skills_sync_loop_error", error=str(exc), exc_info=True)
            with _sync_in_flight_lock:
                _sync_in_flight = False

        _stop_event.wait(_next_sleep_seconds())


def start_background_sync() -> None:
    """Start the sync loop on a daemon thread. Idempotent."""
    global _refresh_thread  # noqa: PLW0603

    if not settings.QA_SKILLS_SYNC_ENABLED:
        logger.info("qa_skills_sync_not_started_disabled")
        return

    if _refresh_thread is not None and _refresh_thread.is_alive():
        return

    _stop_event.clear()
    _refresh_thread = threading.Thread(
        target=_sync_loop,
        name="qa_skills_background_sync",
        daemon=True,
    )
    _refresh_thread.start()
    logger.info("qa_skills_sync_background_task_started")


def stop_background_sync() -> None:
    """Signal the background sync thread to stop after the current tick."""
    global _refresh_thread  # noqa: PLW0603

    if _refresh_thread is not None and _refresh_thread.is_alive():
        _stop_event.set()
        logger.info("qa_skills_sync_background_task_stopped")
    _refresh_thread = None
