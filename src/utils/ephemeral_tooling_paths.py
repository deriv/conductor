"""Ephemeral agent workspace paths that may be written without repo write access.

TestMu layout scaffolding uses throwaway directories under ``/tmp/testmu-*``
or the per-session code-executor workspace. Read-only users and strict authz mode
should still be able to create those files and run local test commands there.
"""

from __future__ import annotations

import os
import re
import tempfile

from src.config.settings import settings
from src.utils.session_workspace import current_session_name, current_session_workspace

_TESTMU_TMP_SEGMENT = re.compile(r"(?:^|/)(?:testmu|lambdatest)-[^/]+(?:/|$)")
# Agents/skills always scaffold under this prefix even when gettempdir() differs (macOS).
_CANONICAL_TMP_ROOT = "/tmp"  # nosec B108
_CONV_TESTMU_TMP_PREFIX = _CANONICAL_TMP_ROOT + "/testmu-"
# Skills always reference this executor workspace root even when
# CODE_EXECUTOR_WORKSPACE_PATH defaults to /tmp in local runs and CI.
_CANONICAL_EXECUTOR_EXEC_ROOT = "/workspace/exec"
_BROWSER_MEDIA_URL_PREFIX = "/browser-media/"
_FILE_PREFIX = "FILE:"


def _testmu_temp_relpath(normalized: str) -> str | None:
    """Return the path relative to ``/tmp`` or the OS temp dir, if TestMu-scoped."""
    if normalized == _CANONICAL_TMP_ROOT or normalized.startswith(
        _CONV_TESTMU_TMP_PREFIX
    ):
        return normalized.removeprefix(_CANONICAL_TMP_ROOT).lstrip("/")
    temp_root = _normalize_path(tempfile.gettempdir())
    if normalized == temp_root or normalized.startswith(temp_root + "/"):
        return normalized[len(temp_root) :].lstrip("/")
    return None


def _normalize_path(path: str) -> str:
    real = os.path.realpath(path, strict=False)
    return real.removeprefix("/private").removeprefix("/System/Volumes/Data")


def _temp_root_relpath(normalized: str) -> str | None:
    """Return the path relative to ``/tmp`` or the OS temp dir, if under either."""
    temp_roots = (_CANONICAL_TMP_ROOT, _normalize_path(tempfile.gettempdir()))
    for temp_root in temp_roots:
        if normalized == temp_root:
            return ""
        if normalized.startswith(temp_root + "/"):
            return normalized[len(temp_root) :].lstrip("/")
    return None


def map_temp_path_to_session_workspace(path: str) -> str | None:
    """Map paths under ``/tmp`` or the OS temp dir into the bound session workspace."""
    ws_root = current_session_workspace()
    if not ws_root or not path or not path.strip():
        return None
    normalized = _normalize_path(path.strip())
    rel = _temp_root_relpath(normalized)
    if rel is None:
        return None
    return ws_root if not rel else os.path.join(ws_root, rel)


def is_testmu_temp_path(path: str) -> bool:
    """Return True for ``/tmp/testmu-*`` style scaffolding directories."""
    if not path or not path.strip():
        return False
    normalized = _normalize_path(path.strip())
    rel = _testmu_temp_relpath(normalized)
    if rel is None:
        return False
    return bool(_TESTMU_TMP_SEGMENT.search((rel or normalized) + "/"))


def is_temp_scoped_path(path: str) -> bool:
    """Return True for ``/tmp/*`` or OS-temp paths that map into the session workspace."""
    if not path or not path.strip():
        return False
    if is_system_temp_root(path):
        return True
    return map_temp_path_to_session_workspace(path) is not None


def is_executor_exec_root(path: str) -> bool:
    """Return True when *path* is the shared ``…/exec`` root for session workspaces."""
    ws_root = current_session_workspace()
    if not ws_root or not path or not path.strip():
        return False
    normalized = _normalize_path(path.strip())
    ws_real = _normalize_path(ws_root)
    parent_exec = os.path.dirname(ws_real.rstrip("/"))
    configured = _normalize_path(
        os.path.join(settings.CODE_EXECUTOR_WORKSPACE_PATH, "exec")
    )
    return normalized in {
        parent_exec,
        configured,
        _normalize_path(_CANONICAL_EXECUTOR_EXEC_ROOT),
    }


def is_system_temp_root(path: str) -> bool:
    """Return True for ``/tmp`` or the OS temp directory root."""
    if not path or not path.strip():
        return False
    normalized = _normalize_path(path.strip())
    if normalized == _CANONICAL_TMP_ROOT:
        return True
    return normalized == _normalize_path(tempfile.gettempdir())


def is_session_workspace_path(path: str) -> bool:
    """Return True when *path* lies inside the bound per-session executor workspace."""
    ws_root = current_session_workspace()
    if not ws_root or not path or not path.strip():
        return False
    normalized = _normalize_path(path.strip())
    ws_real = _normalize_path(ws_root)
    return normalized == ws_real or normalized.startswith(ws_real + "/")


def is_ephemeral_tooling_path(path: str | None) -> bool:
    """Return True for throwaway temp or session-scoped executor paths."""
    if not path:
        return False
    return (
        is_session_workspace_path(path)
        or is_testmu_temp_path(path)
        or is_temp_scoped_path(path)
    )


def map_testmu_path_to_session_workspace(path: str) -> str | None:
    """Map ``/tmp/testmu-*`` to the bound session workspace on the executor."""
    if not is_testmu_temp_path(path):
        return None
    return map_temp_path_to_session_workspace(path)


def unwrap_agent_file_path(path: str) -> str:
    """Strip ``FILE:`` and signed-URL query strings from a tool-result path.

    Browser PDF results look like ``FILE:/tmp/page.pdf``. Screenshots look like
    ``/browser-media/browser/x.png?exp=…&sig=…``. File tools must see the same
    path the rest of the stack already stores.
    """
    raw = (path or "").strip()
    if raw.upper().startswith(_FILE_PREFIX):
        raw = raw[len(_FILE_PREFIX) :].strip()
    if "?" in raw:
        raw = raw.split("?", 1)[0]
    return raw


def resolve_adk_media_disk_path(path: str) -> str | None:
    """Map ``/browser-media/...`` (or a path under ``BROWSER_MEDIA_PATH``) to disk.

    Those files live on conductor-server, not the code-executor volume. ``None``
    means this is not ADK media (caller should keep normal /tmp remap).
    """
    raw = unwrap_agent_file_path(path)
    if not raw:
        return None
    media_root = os.path.realpath(settings.BROWSER_MEDIA_PATH)
    if raw.startswith(_BROWSER_MEDIA_URL_PREFIX):
        rel = raw[len(_BROWSER_MEDIA_URL_PREFIX) :].lstrip("/")
        candidate = os.path.join(settings.BROWSER_MEDIA_PATH, rel)
    elif "://" in raw and _BROWSER_MEDIA_URL_PREFIX in raw:
        rel = raw.split(_BROWSER_MEDIA_URL_PREFIX, 1)[1].lstrip("/")
        candidate = os.path.join(settings.BROWSER_MEDIA_PATH, rel)
    else:
        candidate = raw
    disk = os.path.realpath(candidate)
    if disk == media_root or disk.startswith(media_root + os.sep):
        return disk
    return None


def resolve_executor_hosted_path(path: str) -> tuple[str | None, str]:
    """Return ``(session_name, executor_path)`` when *path* belongs on code-executor.

    ADK browser-media stays local (``session_name is None``) even when the
    default ``BROWSER_MEDIA_PATH`` sits under ``/tmp``.
    """
    raw = unwrap_agent_file_path(path)
    media = resolve_adk_media_disk_path(raw)
    if media is not None:
        return None, media
    session_name = current_session_name()
    if session_name is None:
        return None, raw
    if is_session_workspace_path(raw):
        return session_name, raw
    ws_root = current_session_workspace()
    if ws_root and is_executor_exec_root(raw):
        return session_name, ws_root
    if ws_root and is_system_temp_root(raw):
        return session_name, ws_root
    mapped = map_temp_path_to_session_workspace(raw)
    if mapped is not None:
        return session_name, mapped
    return None, raw


_PATH_VALUE_FLAGS = frozenset({"--prefix"})


def remap_command_paths_for_executor(command: list[str]) -> list[str]:
    """Rewrite temp and session path arguments for code-executor execution."""
    if not command:
        return command
    remapped: list[str] = [command[0]]
    for i, arg in enumerate(command[1:], start=1):
        prev = command[i - 1]
        if prev in _PATH_VALUE_FLAGS or (
            not arg.startswith("-") and ("/" in arg or arg in {".", ".."})
        ):
            _, executor_path = resolve_executor_hosted_path(arg)
            remapped.append(executor_path)
        else:
            remapped.append(arg)
    return remapped


_PATH_ARG_KEYS = (
    "file_path",
    "directory_path",
    "source_path",
    "destination_path",
    "dest_path",
    "working_directory",
    "path",
)


def extract_tool_paths_from_kwargs(kwargs: dict) -> list[str]:
    """Collect filesystem paths from common tool argument names."""
    paths: list[str] = []
    for key in _PATH_ARG_KEYS:
        value = kwargs.get(key)
        if isinstance(value, str) and value.strip():
            paths.append(value)
    return paths


def ephemeral_tooling_paths_only(paths: list[str]) -> bool:
    """Return True when every supplied path is an ephemeral tooling path."""
    return bool(paths) and all(is_ephemeral_tooling_path(path) for path in paths)
