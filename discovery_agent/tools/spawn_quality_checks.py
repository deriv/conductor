"""Spawn an isolated quality-checks worker (AgentTool). Collect to file per group."""

from __future__ import annotations

import concurrent.futures
import os
import re
import threading
import uuid
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

from google.adk.tools import ToolContext
from google.adk.tools.agent_tool import AgentTool

from src.browser.client import BrowserClient
from src.logging import get_logger
from src.tools.executor_client import run_sync
from src.tools.file_system_allowed_paths import (
    create_directory,
    search_files,
    write_file,
)
from src.tools.file_system_common import executor_path_info
from src.utils.session_workspace import current_session_name, current_session_workspace

logger = get_logger(__name__)

SPAWN_TOOL_NAME = "spawn_quality_checks_worker"
COLLECT_TOOL_NAME = "collect_quality_checks_worker"
MAX_CONCURRENT_WORKERS = 3
_SPAWN_SLOTS = threading.Semaphore(MAX_CONCURRENT_WORKERS)
# session_key → spawn_id → future. Semaphore stays process-wide (browser cap).
_JOBS: dict[str, dict[str, concurrent.futures.Future[dict[str, Any]]]] = {}
_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=MAX_CONCURRENT_WORKERS, thread_name_prefix="qchecks"
)
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

KNOWN_DOMAIN_SLUGS: frozenset[str] = frozenset(
    {
        "usability",
        "accessibility",
        "responsive",
        "network",
        "device-performance",
        "web-performance",
        "core-web-vitals",
        "api-performance",
        "api-contract",
        "api-call-efficiency",
        "caching",
        "realtime",
        "mobile",
        "memory",
        "visual",
        "seo",
        "resilience",
        "localisation",
        "observability",
        "security",
    }
)

# Pack applicability.md uses prefixes (USAB, PERF-WEB). The allowlist is filenames.
DOMAIN_PREFIX_ALIASES: dict[str, str] = {
    "usab": "usability",
    "a11y": "accessibility",
    "resp": "responsive",
    "net": "network",
    "perf-device": "device-performance",
    "perf-web": "web-performance",
    "cwv": "core-web-vitals",
    "perf-api": "api-performance",
    "api": "api-contract",
    "apicall": "api-call-efficiency",
    "cache": "caching",
    "crash": "mobile",
    "mem": "memory",
    "vis": "visual",
    "resil": "resilience",
    "l10n": "localisation",
    "obs": "observability",
    "sec": "security",
}


@lru_cache(maxsize=1)
def _worker_tool() -> AgentTool:
    from discovery_agent.sub_agents.quality_checks_worker import (  # noqa: PLC0415
        quality_checks_worker_agent,
    )

    return AgentTool(agent=quality_checks_worker_agent)


def reset_spawn_runtime() -> None:
    """Drop in-flight jobs and the concurrency cap. Tests only."""
    global _SPAWN_SLOTS
    for jobs in _JOBS.values():
        for task in jobs.values():
            task.cancel()
    _JOBS.clear()
    _SPAWN_SLOTS = threading.Semaphore(MAX_CONCURRENT_WORKERS)


def _session_key() -> str:
    return current_session_name() or current_session_workspace() or ""


def _session_jobs() -> dict[str, concurrent.futures.Future[dict[str, Any]]]:
    return _JOBS.setdefault(_session_key(), {})


def _remaining() -> int:
    return len(_session_jobs())


def _canonicalize_domain(raw: str) -> str:
    key = raw.strip().lower()
    if key in KNOWN_DOMAIN_SLUGS:
        return key
    return DOMAIN_PREFIX_ALIASES.get(key, key)


def _parse_domains(domains: str | list[str]) -> list[str]:
    if isinstance(domains, list):
        parts = [str(item).strip() for item in domains]
    else:
        parts = [item.strip() for item in str(domains).split(",")]
    slugs: list[str] = []
    seen: set[str] = set()
    for part in parts:
        if not part:
            continue
        slug = _canonicalize_domain(part)
        if slug in seen:
            continue
        seen.add(slug)
        slugs.append(slug)
    return slugs


def _safe_segment(value: str, *, field: str) -> str | dict[str, Any]:
    text = (value or "").strip()
    if not _SAFE_SEGMENT.match(text):
        return {
            "status": "failed",
            "skip_reason": "spawn_failed",
            "error": f"{field} must be 1–64 chars [A-Za-z0-9._-]",
        }
    return text


def _norm_path(path: str) -> str:
    raw = os.path.expanduser((path or "").strip())
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = current_session_workspace()
    if workspace:
        return os.path.normpath(os.path.join(workspace, raw))
    return os.path.normpath(os.path.abspath(raw))


def _under_workspace(path: str, workspace: str) -> bool:
    candidate = os.path.normpath(path)
    root = os.path.normpath(workspace)
    return candidate == root or candidate.startswith(root + os.sep)


def _is_existing_directory(path: str) -> bool:
    """True when *path* is a directory on the executor volume or local disk.

    Clone dirs live on the code-executor workspace. ``os.path.isdir`` on
    conductor-server is false for those paths even when ``read_text_file`` works.
    """
    item = executor_path_info(path)
    if item is not None:
        return bool(item.get("is_dir"))
    return os.path.isdir(path)


def validate_spawn_args(
    *,
    run_id: str,
    isolation_group: str,
    domains: str | list[str],
    starting_url: str,
    clone_path: str,
    surfaces: str | list[str] | None = None,
    severity: str | None = None,
    ticket_id: str | None = None,
    file_issues: bool | None = None,
) -> str | None:
    """Return an error message, or None if the spawn may start."""
    if surfaces not in (None, "", []):
        return "do not pass a surface list; workers walk from starting_url"
    if severity:
        return "do not pass severity; the parent labels after compile"
    if ticket_id:
        return "do not pass ticket ids"
    if file_issues:
        return "workers must not file issues"
    if not (run_id or "").strip():
        return "run_id is required"
    if not (isolation_group or "").strip():
        return "isolation_group is required"
    slugs = _parse_domains(domains)
    if not slugs:
        return "domains is required"
    unknown = [slug for slug in slugs if slug not in KNOWN_DOMAIN_SLUGS]
    if unknown:
        return f"unknown domain slug(s): {', '.join(unknown)}"
    parsed = urlparse((starting_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return "starting_url must be http(s)"
    if not (clone_path or "").strip():
        return "clone_path is required"
    clone = _norm_path(clone_path)
    workspace = current_session_workspace()
    if workspace and not _under_workspace(clone, workspace):
        return "clone_path must be under the session workspace"
    if not _is_existing_directory(clone):
        return "clone_path is not a directory"
    return None


def _observation_dir(run_id: str, isolation_group: str, clone_path: str) -> str:
    workspace = current_session_workspace()
    base = os.path.normpath(workspace) if workspace else os.path.dirname(clone_path)
    return os.path.join(base, "qvalidator", run_id, isolation_group)


def _observation_paths(directory: str) -> list[str]:
    item = executor_path_info(directory)
    if item is not None:
        if not item.get("is_dir"):
            return []
        matches = search_files(directory, r".+")
        if not isinstance(matches, list):
            return []
        if matches and isinstance(matches[0], dict) and "error" in matches[0]:
            return []
        return sorted(
            {
                str(row["path"])
                for row in matches
                if isinstance(row, dict) and row.get("path")
            }
        )
    if not os.path.isdir(directory):
        return []
    paths: list[str] = []
    for root, _, files in os.walk(directory):
        paths.extend(os.path.join(root, name) for name in files)
    return sorted(paths)


def _ensure_observation_dir(directory: str) -> None:
    result = create_directory(directory)
    if isinstance(result, dict) and result.get("error"):
        logger.debug(
            "spawn_observation_dir_mkdir_failed",
            path=directory,
            error=str(result.get("error")),
        )


def _flush_observations(directory: str, text: str) -> None:
    _ensure_observation_dir(directory)
    result = write_file(os.path.join(directory, "observations.md"), text)
    if isinstance(result, dict) and result.get("error"):
        logger.debug(
            "spawn_observation_flush_failed",
            path=directory,
            error=str(result.get("error")),
        )


def _stop_profile(profile: str) -> None:
    client = BrowserClient()
    try:
        client.stop(profile)
    except Exception as exc:  # noqa: BLE001
        logger.debug(
            "spawn_browser_profile_stop_failed", profile=profile, error=str(exc)
        )


def _child_request(
    *,
    run_id: str,
    isolation_group: str,
    domains: list[str],
    starting_url: str,
    clone_path: str,
    observation_dir: str,
    browser_profile: str,
    walk_recipe: str,
    worker_prompt: str,
) -> str:
    return "\n".join(
        [
            f"run_id: {run_id}",
            f"isolation_group: {isolation_group}",
            f"domains: {', '.join(domains)}",
            f"starting_url: {starting_url}",
            f"clone_path: {clone_path}",
            f"observation_dir: {observation_dir}",
            f"browser_profile: {browser_profile}",
            f"walk_recipe: {walk_recipe or '(none)'}",
            f"worker_prompt: {worker_prompt or '(none)'}",
            "",
            "Pass profile=" + browser_profile + " on every browser_tool call.",
            "Write observations under observation_dir before leaving each surface.",
            "Isolation (do not combine in one spawn): perf/CWV × network shaping;",
            "visual pixel baselines × locale/RTL; A11Y every-state × one happy-path",
            "screenshot; two accounts on one warmed origin unless the check is",
            "cross-account. Prefer clone skills/quality-validator/references/",
            "applicability.md when that file exists; otherwise use the four rows above.",
        ]
    )


def _run_worker(
    *,
    spawn_id: str,
    browser_profile: str,
    obs_dir: str,
    slugs: list[str],
    group_seg: str,
    request: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    with _SPAWN_SLOTS:
        try:
            generated = run_sync(
                _worker_tool().run_async(
                    args={"request": request}, tool_context=tool_context
                )
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("spawn_quality_checks_failed", error=exc, spawn_id=spawn_id)
            _stop_profile(browser_profile)
            return {
                "status": "failed",
                "skip_reason": "spawn_failed",
                "spawn_id": spawn_id,
                "browser_profile": browser_profile,
                "observation_paths": _observation_paths(obs_dir),
                "error": str(exc),
                "isolation_group": group_seg,
                "domains": slugs,
            }

    text = generated if isinstance(generated, str) else str(generated)
    if text.strip() and not _observation_paths(obs_dir):
        _flush_observations(obs_dir, text)

    paths = _observation_paths(obs_dir)
    _stop_profile(browser_profile)
    if not paths:
        return {
            "status": "failed",
            "skip_reason": "evidence_incomplete",
            "spawn_id": spawn_id,
            "browser_profile": browser_profile,
            "observation_paths": [],
            "error": "worker returned no observation files",
            "isolation_group": group_seg,
            "domains": slugs,
        }
    return {
        "status": "ok",
        "spawn_id": spawn_id,
        "browser_profile": browser_profile,
        "observation_paths": paths,
        "domains": slugs,
        "isolation_group": group_seg,
    }


def spawn_quality_checks_worker(
    run_id: str,
    isolation_group: str,
    domains: str,
    starting_url: str,
    clone_path: str,
    tool_context: ToolContext,
    walk_recipe: str = "",
    worker_prompt: str = "",
) -> dict[str, Any]:
    """Start one quality-checks isolation group. Returns immediately.

    Call collect_quality_checks_worker after spawn returns running. Omit
    spawn_id to take the first finished group and file it; other workers
    keep running. At most three workers run at once; extra starts wait.

    Args:
        run_id: This EXPLORE run id (filesystem-safe).
        isolation_group: Applicability.md group id (W1, W2, W3, W4).
        domains: Comma-separated slugs for this group. Filenames
            (usability, visual, web-performance) or pack prefixes
            (USAB, VIS, PERF-WEB, CWV) both work.
        starting_url: http(s) URL to walk from. Workers click real links;
            do not pass a page list as a separate argument.
        clone_path: Existing quality-automation clone under the session workspace.
        walk_recipe: Optional viewport/network/cache/auth/repetitions.
        worker_prompt: The worker prompt. Copy the shared child prompt from
            the pack quality-validator SKILL.md, append that group's W1–W4
            addendum from applicability.md, then any extra from the EXPLORE
            query (e.g. stop after 5 pages **only** if the EXPLORE Task said
            so). Optional checklist items are a short list of surface or
            journey names from clone knowledge/ (floor), not hrefs, not a
            parent-walk map, and not a stop. Do not browse to build this list.

    """
    error = validate_spawn_args(
        run_id=run_id,
        isolation_group=isolation_group,
        domains=domains,
        starting_url=starting_url,
        clone_path=clone_path,
    )
    if error:
        logger.info("spawn_quality_checks_rejected", error=error)
        return {"status": "failed", "skip_reason": "spawn_failed", "error": error}

    run_seg = _safe_segment(run_id, field="run_id")
    if isinstance(run_seg, dict):
        return run_seg
    group_seg = _safe_segment(isolation_group, field="isolation_group")
    if isinstance(group_seg, dict):
        return group_seg

    slugs = _parse_domains(domains)
    clone = _norm_path(clone_path)
    spawn_id = uuid.uuid4().hex[:12]
    browser_profile = f"qchecks-{spawn_id}"
    obs_dir = _observation_dir(run_seg, group_seg, clone)
    _ensure_observation_dir(obs_dir)

    request = _child_request(
        run_id=run_seg,
        isolation_group=group_seg,
        domains=slugs,
        starting_url=starting_url.strip(),
        clone_path=clone,
        observation_dir=obs_dir,
        browser_profile=browser_profile,
        walk_recipe=walk_recipe,
        worker_prompt=worker_prompt,
    )

    _session_jobs()[spawn_id] = _EXECUTOR.submit(
        _run_worker,
        spawn_id=spawn_id,
        browser_profile=browser_profile,
        obs_dir=obs_dir,
        slugs=slugs,
        group_seg=group_seg,
        request=request,
        tool_context=tool_context,
    )
    return {
        "status": "running",
        "spawn_id": spawn_id,
        "browser_profile": browser_profile,
        "observation_dir": obs_dir,
        "domains": slugs,
        "isolation_group": group_seg,
        "remaining": _remaining(),
    }


def collect_quality_checks_worker(spawn_id: str = "") -> dict[str, Any]:
    """Wait for one finished isolation group. File that group; others keep running.

    Omit spawn_id to take whichever worker finished first. Repeat until
    remaining is 0. Do not compile a spawn that is still running.
    """
    jobs = _session_jobs()
    wanted = (spawn_id or "").strip()
    if wanted:
        task = jobs.get(wanted)
        if task is None:
            return {
                "status": "failed",
                "skip_reason": "spawn_failed",
                "spawn_id": wanted,
                "error": "unknown spawn_id",
                "remaining": _remaining(),
            }
        result = dict(task.result())
        jobs.pop(wanted, None)
        result["remaining"] = _remaining()
        return result

    pending = list(jobs.items())
    if not pending:
        return {"status": "idle", "remaining": 0}

    done, _unused = concurrent.futures.wait(
        {task for _sid, task in pending},
        return_when=concurrent.futures.FIRST_COMPLETED,
    )
    finished = next(iter(done))
    sid = next(sid for sid, task in pending if task is finished)
    if finished.cancelled():
        result = {
            "status": "failed",
            "skip_reason": "spawn_failed",
            "spawn_id": sid,
            "error": "cancelled",
        }
    else:
        exc = finished.exception()
        if exc is not None:
            result = {
                "status": "failed",
                "skip_reason": "spawn_failed",
                "spawn_id": sid,
                "error": str(exc),
            }
        else:
            result = dict(finished.result())
    jobs.pop(sid, None)
    result["remaining"] = _remaining()
    return result


spawn_quality_checks_worker.__name__ = SPAWN_TOOL_NAME
collect_quality_checks_worker.__name__ = COLLECT_TOOL_NAME
