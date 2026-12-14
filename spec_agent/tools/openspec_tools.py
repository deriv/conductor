"""Safe OpenSpec lifecycle tools for the spec agent."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Literal

from src.logging import get_logger
from src.logging.sanitizer import sanitize_command_for_logging
from src.tools.authz import AgentAuthorizationError, check_write_access
from src.tools.file_system_common import executor_path_info, is_path_within_allowed_dirs
from src.utils.routed_command import run_routed_command

logger = get_logger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SAFE_ARTIFACT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_ALLOWED_VALIDATE_TYPES = {"change", "spec"}
_ALLOWED_INIT_TOOLS = {"all", "none", "pi"}
_SECRET_SUFFIXES = (
    "_TOKEN",
    "_KEY",
    "_SECRET",
    "_PASSWORD",
    "_PASS",
    "_APIKEY",
    "_API_KEY",
    "_AUTH",
    "_CREDENTIAL",
    "_CREDENTIALS",
    "_PRIVATE",
    "_CERT",
)
_SECRET_PREFIXES = ("OPENAI_", "SLACK_", "CF_ACCESS_", "SUPABASE_", "OKTA_")
_ALLOWED_ENV_VARS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TMPDIR",
        "TMP",
        "TEMP",
        "TERM",
        "SHELL",
    }
)


class OpenSpecToolError(ValueError):
    """Raised when an OpenSpec tool receives unsafe or invalid input."""


def _is_secret_env_var_name(name: str) -> bool:
    """Return True when an environment variable name looks secret-like."""
    upper = name.upper()
    return any(upper.endswith(suffix) for suffix in _SECRET_SUFFIXES) or any(
        upper.startswith(prefix) for prefix in _SECRET_PREFIXES
    )


def _safe_env() -> dict[str, str]:
    """Return a minimal environment for OpenSpec subprocesses."""
    return {
        key: value
        for key, value in os.environ.items()
        if key in _ALLOWED_ENV_VARS and not _is_secret_env_var_name(key)
    }


def _error(message: str, *, command: list[str] | None = None) -> dict[str, Any]:
    """Build a consistent tool error payload."""
    payload: dict[str, Any] = {"ok": False, "error": message}
    if command is not None:
        payload["command"] = sanitize_command_for_logging(command)
    return payload


def _validate_token(value: str, field_name: str) -> str:
    """Validate a user-provided OpenSpec token such as a change or item name."""
    if not isinstance(value, str) or not value:
        raise OpenSpecToolError(f"{field_name} must be a non-empty string.")
    if not _SAFE_TOKEN_RE.fullmatch(value):
        raise OpenSpecToolError(
            f"{field_name} contains unsupported characters. Use letters, numbers, '.', '_', or '-'."
        )
    if ".." in value:
        raise OpenSpecToolError(f"{field_name} must not contain path traversal.")
    return value


def _validate_artifact_id(artifact_id: str) -> str:
    """Validate an OpenSpec artifact identifier."""
    if not isinstance(artifact_id, str) or not artifact_id:
        raise OpenSpecToolError("artifact_id must be a non-empty string.")
    if not _SAFE_ARTIFACT_RE.fullmatch(artifact_id):
        raise OpenSpecToolError(
            "artifact_id contains unsupported characters. Use letters, numbers, '_' or '-'."
        )
    return artifact_id


def _ensure_existing_directory(path: Path) -> None:
    """Require *path* to be a directory on local disk or the code-executor.

    ``create_directory`` / ``write_file`` host paths under the bound session
    workspace on the code-executor volume, which is invisible to a plain
    ``Path.exists()`` on conductor-server. Prefer the executor metadata when the
    path is session-hosted; otherwise fall back to the local filesystem.
    """
    item = executor_path_info(str(path))
    if item is not None:
        if not item.get("is_dir"):
            raise OpenSpecToolError("project_path must point to a directory.")
        return
    if not path.exists():
        raise OpenSpecToolError("project_path must point to an existing directory.")
    if not path.is_dir():
        raise OpenSpecToolError("project_path must point to a directory.")


def _resolve_project_path(project_path: str | None) -> Path:
    """Resolve and validate the temporary project directory used as OpenSpec cwd."""
    if not project_path:
        raise OpenSpecToolError(
            "project_path is required. OpenSpec tools must target an explicit "
            "directory under /tmp and must never default to the application repo."
        )

    raw_path = Path(project_path).expanduser()
    candidate = raw_path if raw_path.is_absolute() else _REPO_ROOT / raw_path
    resolved = candidate.resolve(strict=False)

    if ".." in candidate.parts:
        raise OpenSpecToolError("project_path must not contain path traversal.")
    if ".git" in resolved.parts:
        raise OpenSpecToolError("project_path must not point inside a .git directory.")
    _ensure_existing_directory(resolved)

    if resolved == _REPO_ROOT or str(resolved).startswith(str(_REPO_ROOT) + os.sep):
        raise OpenSpecToolError(
            "project_path must not be the application repo. Use an explicit project "
            "directory under /tmp."
        )

    temp_root = Path(tempfile.gettempdir()).resolve()
    if not is_path_within_allowed_dirs(
        str(resolved),
        [str(temp_root)],
        allow_system_temp=True,
    ):
        raise OpenSpecToolError("project_path must be inside /tmp.")

    return resolved


def _parse_json(stdout: str, command: list[str]) -> dict[str, Any]:
    """Parse JSON command output into a structured payload."""
    try:
        data = json.loads(stdout or "null")
    except json.JSONDecodeError as exc:
        return {
            "ok": False,
            "command": sanitize_command_for_logging(command),
            "stdout": stdout,
            "error": f"OpenSpec returned invalid JSON: {exc}",
        }
    return {
        "ok": True,
        "command": sanitize_command_for_logging(command),
        "data": data,
    }


def _run_openspec(
    command: list[str],
    *,
    parse_json: bool = True,
    project_path: str | None = None,
) -> dict[str, Any]:
    """Run a validated OpenSpec command and return a structured result."""
    try:
        cwd = _resolve_project_path(project_path)
    except OpenSpecToolError as exc:
        return _error(str(exc), command=command)

    sanitized_command = sanitize_command_for_logging(command)
    logger.info("running_openspec_command", command=sanitized_command, cwd=str(cwd))

    result = run_routed_command(
        command,
        working_directory=str(cwd),
        env_vars=_safe_env(),
    )

    if result.returncode == 127:
        return _error("OpenSpec CLI executable was not found.", command=command)
    if result.returncode == 124:
        return _error("OpenSpec command timed out.", command=command)

    if result.returncode != 0:
        logger.warning(
            "openspec_command_failed",
            command=sanitized_command,
            returncode=result.returncode,
            stderr=result.stderr,
        )
        return {
            "ok": False,
            "command": sanitized_command,
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "error": "OpenSpec command failed.",
        }

    if parse_json:
        return _parse_json(result.stdout, command)
    return {
        "ok": True,
        "command": sanitized_command,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }


def _require_write(tool_name: str) -> dict[str, Any] | None:
    """Return an error payload when the caller lacks write access."""
    try:
        check_write_access(tool_name=tool_name)
    except AgentAuthorizationError as exc:
        logger.warning("openspec_write_access_denied", tool=tool_name, error=exc)
        return _error(str(exc))
    return None


def openspec_init_project(
    project_path: str,
    tools: Literal["all", "none", "pi"] = "pi",
    force: bool = False,
) -> dict[str, Any]:
    """Initialize OpenSpec in an existing project directory."""
    write_error = _require_write("openspec_init_project")
    if write_error:
        return write_error
    if tools not in _ALLOWED_INIT_TOOLS:
        return _error("tools must be one of: all, none, pi.")

    command = ["openspec", "init", ".", "--tools", tools]
    if force:
        command.append("--force")
    return _run_openspec(command, parse_json=False, project_path=project_path)


def openspec_list_changes(
    project_path: str,
    item_type: Literal["changes", "specs"] = "changes",
    sort: Literal["recent", "name"] = "recent",
) -> dict[str, Any]:
    """List OpenSpec changes or specs as structured JSON."""
    if item_type not in {"changes", "specs"}:
        return _error("item_type must be either 'changes' or 'specs'.")
    if sort not in {"recent", "name"}:
        return _error("sort must be either 'recent' or 'name'.")

    command = ["openspec", "list", f"--{item_type}", "--sort", sort, "--json"]
    return _run_openspec(command, project_path=project_path)


def openspec_create_change(
    change_name: str,
    project_path: str,
) -> dict[str, Any]:
    """Create a new OpenSpec change and return the resulting status when possible."""
    write_error = _require_write("openspec_create_change")
    if write_error:
        return write_error
    try:
        change_name = _validate_token(change_name, "change_name")
    except OpenSpecToolError as exc:
        return _error(str(exc))

    create_command = ["openspec", "new", "change", change_name]
    create_result = _run_openspec(
        create_command,
        parse_json=False,
        project_path=project_path,
    )
    if not create_result.get("ok"):
        return create_result

    status_command = ["openspec", "status", "--change", change_name, "--json"]
    status_result = _run_openspec(status_command, project_path=project_path)
    return {
        "ok": bool(status_result.get("ok")),
        "command": create_result.get("command"),
        "stdout": create_result.get("stdout", ""),
        "status": status_result.get("data"),
        "status_error": status_result.get("error"),
    }


def openspec_get_status(
    project_path: str,
    change_name: str | None = None,
) -> dict[str, Any]:
    """Return OpenSpec status as structured JSON for one change.

    `change_name` should almost always be passed. The OpenSpec CLI only
    accepts an omitted `change_name` when zero changes exist in the project;
    if any changes exist it exits non-zero with "Missing required option
    --change" (surfaced here via `stderr`/`error`). Use
    `openspec_list_changes` first to discover a change name when unsure.
    """
    command = ["openspec", "status", "--json"]
    if change_name:
        try:
            change_name = _validate_token(change_name, "change_name")
        except OpenSpecToolError as exc:
            return _error(str(exc))
        command = ["openspec", "status", "--change", change_name, "--json"]
    return _run_openspec(command, project_path=project_path)


def openspec_get_instructions(
    artifact_id: str,
    change_name: str,
    project_path: str,
) -> dict[str, Any]:
    """Return OpenSpec artifact instructions as structured JSON."""
    try:
        artifact_id = _validate_artifact_id(artifact_id)
        change_name = _validate_token(change_name, "change_name")
    except OpenSpecToolError as exc:
        return _error(str(exc))

    command = [
        "openspec",
        "instructions",
        artifact_id,
        "--change",
        change_name,
        "--json",
    ]
    return _run_openspec(command, project_path=project_path)


def openspec_get_apply_instructions(
    change_name: str,
    project_path: str,
) -> dict[str, Any]:
    """Return OpenSpec apply instructions as structured JSON."""
    try:
        change_name = _validate_token(change_name, "change_name")
    except OpenSpecToolError as exc:
        return _error(str(exc))

    command = [
        "openspec",
        "instructions",
        "apply",
        "--change",
        change_name,
        "--json",
    ]
    return _run_openspec(command, project_path=project_path)


def openspec_validate_item(
    project_path: str,
    item_name: str | None = None,
    item_type: Literal["change", "spec"] | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Validate an OpenSpec change or spec and return structured JSON."""
    command = ["openspec", "validate"]
    if item_name:
        try:
            item_name = _validate_token(item_name, "item_name")
        except OpenSpecToolError as exc:
            return _error(str(exc))
        command.append(item_name)
    if item_type:
        if item_type not in _ALLOWED_VALIDATE_TYPES:
            return _error("item_type must be either 'change' or 'spec'.")
        command.extend(["--type", item_type])
    if strict:
        command.append("--strict")
    command.append("--json")
    return _run_openspec(command, project_path=project_path)
