"""Shared helpers for write-capable file-system tools."""

import base64
import fnmatch
import mimetypes
import os
import re
import shutil
import tempfile
from typing import Any

from src.config.settings import settings
from src.tools.executor_client import (
    call_executor_file_op as _executor_file_op,
)
from src.tools.testmu_yml_normalize import (
    is_testmu_yml_path,
    normalize_testmu_yml,
)
from src.utils.ephemeral_tooling_paths import (
    map_temp_path_to_session_workspace,
    resolve_adk_media_disk_path,
    resolve_executor_hosted_path,
    unwrap_agent_file_path,
)
from src.utils.routed_command import run_routed_command
from src.utils.session_workspace import current_session_name, current_session_workspace

# Filename patterns that should never be readable or writable by agent tools,
# regardless of whether the path is inside an allowed directory.
_SENSITIVE_FILENAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa",
    "id_rsa.*",
    "id_ed25519",
    "id_ed25519.*",
    "*.ovpn",
    "*credentials*.json",
    "*service-account*.json",
    "*serviceaccount*.json",
    ".netrc",
    ".aws/credentials",
    ".ssh/*",
)


def is_sensitive_path(path: str) -> bool:
    """Return True if the basename of *path* matches a known sensitive pattern."""
    basename = os.path.basename(os.path.normpath(path))
    for pattern in _SENSITIVE_FILENAME_PATTERNS:
        if fnmatch.fnmatch(basename, pattern):
            return True
        # Also check the last two path components for sub-paths like .ssh/id_rsa
        tail = "/".join(path.replace("\\", "/").split("/")[-2:])
        if fnmatch.fnmatch(tail, pattern):
            return True
    return False


def normalize_real_path(path: str) -> str:
    """Normalize macOS-prefixed real paths to a stable form."""
    return (
        os.path.realpath(path)
        .removeprefix("/private")
        .removeprefix("/System/Volumes/Data")
    )


def _path_in_executor_workspace(path: str) -> bool:
    """Return True when *path* resolves inside the bound session's executor workspace."""
    ws_root = current_session_workspace()
    if ws_root is None:
        return False
    ws_real = normalize_real_path(ws_root)
    real_path = normalize_real_path(path)
    return real_path == ws_real or real_path.startswith(ws_real + "/")


def _session_for_executor_op(path: str) -> str | None:
    """Return the bound session name when *path* should be routed to the code-executor.

    A session workspace is bound for every agent request, but not every tool
    call operates on files inside that executor-managed volume — e.g. the
    Code Reviewer clones PR repositories into their own local temp directory
    (`src.tools.github_review`), which the code-executor pod never mounts.
    TestMu scaffolding under ``/tmp/testmu-*`` is remapped to the
    session workspace so writes and ``run_command`` share the same executor tree.
    Only forward to the executor when the path is actually inside the bound
    workspace; otherwise let the caller fall back to local filesystem access.
    """
    session_name, _ = resolve_executor_hosted_path(path)
    return session_name


def _resolve_executor_write(
    path: str,
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    """Resolve whether a mutating file op should go to the code-executor.

    Returns ``(session_name, executor_path, error)``. When a session is bound and
    an executor is configured, writes must target the session workspace (including
    TestMu temp paths remapped via ``resolve_executor_hosted_path``). Local
    writes use the resolved path so ``FILE:`` / ``/browser-media`` prefixes
    cannot be treated as literal filenames.
    """
    session_name, resolved = resolve_executor_hosted_path(path)
    if not settings.CODE_EXECUTOR_URL:
        return None, resolved, None
    if session_name is not None:
        return session_name, resolved, None
    if current_session_name() is not None:
        ws_root = current_session_workspace() or ""
        return (
            None,
            None,
            {
                "error": (
                    "Access denied: File writes must target the session workspace "
                    f"when a session is bound. Write to a path under {ws_root} instead."
                )
            },
        )
    return None, resolved, None


def _file_op(endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST a file op to the code-executor and return its JSON response."""
    return _executor_file_op(endpoint, payload)


def executor_session_for_path(path: str) -> str | None:
    """Return the bound executor session for *path*, if the path is executor-hosted."""
    return _session_for_executor_op(path)


def executor_path_info(path: str) -> dict[str, Any] | None:
    """Return executor-side metadata for a file or directory path.

    The server container cannot stat paths under the executor workspace volume.
    Listing the parent directory gives us the metadata returned by the executor
    without exposing unrelated session files.
    """
    session_name, executor_path = resolve_executor_hosted_path(path)
    if session_name is None:
        return None

    normalized = os.path.normpath(executor_path)
    parent = os.path.dirname(normalized) or "."
    basename = os.path.basename(normalized)
    result = _file_op("list", {"session_name": session_name, "path": parent})
    if "error" not in result:
        for item in result.get("items", []):
            if item.get("name") == basename:
                return item

    # If the path itself is a directory, parent listing may not be available
    # for the workspace root. A successful self-list still proves it exists.
    self_result = _file_op(
        "list", {"session_name": session_name, "path": executor_path}
    )
    if "error" in self_result:
        return None
    return {
        "path": path,
        "name": basename,
        "size": 0,
        "is_dir": True,
    }


def file_size(file_path: str) -> int:
    """Return file size for local or executor-hosted files."""
    item = executor_path_info(file_path)
    if item is not None:
        return int(item.get("size") or 0)
    _, resolved = resolve_executor_hosted_path(file_path)
    return os.path.getsize(resolved)


def read_file_bytes(file_path: str) -> bytes:
    """Return raw bytes for a local or executor-hosted file.

    Files the agent produced inside the bound session workspace (screenshots,
    traces, artifacts) live on the code-executor volume, which this container
    never mounts, so they must be fetched over ``/files/read_binary``.

    ``/browser-media/...`` and ``BROWSER_MEDIA_PATH`` stay on this container
    even when a session is bound — those captures are not on the executor.

    Raises ``FileNotFoundError`` when the file is missing and ``OSError`` for
    any other executor-side failure.
    """
    session_name, resolved = resolve_executor_hosted_path(file_path)
    if session_name is None:
        with open(resolved, "rb") as f:
            return f.read()

    executor_path = resolved
    result = _file_op(
        "read_binary", {"session_name": session_name, "path": executor_path}
    )
    error = result.get("error")
    if error:
        if "not found" in str(error).lower():
            raise FileNotFoundError(str(error))
        raise OSError(str(error))
    try:
        return base64.b64decode(result["content_base64"], validate=True)
    except (KeyError, TypeError, ValueError) as exc:
        raise OSError("Executor returned invalid binary file data.") from exc


def read_media_file(
    file_path: str,
    *,
    is_path_allowed: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """Read a binary media file via the same path rules as ``read_file_bytes``."""
    if not is_path_allowed(file_path):
        return {"error": "Access denied: File is outside the allowed directory."}
    try:
        _, resolved = resolve_executor_hosted_path(file_path)
        content = read_file_bytes(file_path)
        return {
            "path": resolved,
            "name": os.path.basename(resolved),
            "content": base64.b64encode(content).decode("utf-8"),
            "size": len(content),
            "mime_type": mimetypes.guess_type(resolved)[0],
        }
    except FileNotFoundError:
        return {"error": f"File not found: {file_path}"}
    except OSError as exc:
        return {"error": str(exc)}


def get_file_info(
    file_path: str,
    *,
    is_path_allowed: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """Return metadata, resolving ``FILE:`` / ``/browser-media/`` / ``/tmp`` first."""
    if not is_path_allowed(file_path):
        return {"error": "Access denied: File is outside the allowed directory."}

    session_name, resolved = resolve_executor_hosted_path(file_path)
    try:
        if session_name is not None:
            item = executor_path_info(file_path)
            if item is not None:
                return {
                    "path": resolved,
                    "name": item.get("name", os.path.basename(resolved)),
                    "size": item.get("size", 0),
                    "is_dir": item.get("is_dir", False),
                }
        stats = os.stat(resolved)
        return {
            "path": resolved,
            "name": os.path.basename(resolved),
            "size": stats.st_size,
            "last_modified": stats.st_mtime,
            "created": stats.st_ctime,
            "is_dir": os.path.isdir(resolved),
        }
    except FileNotFoundError:
        return {"error": f"File not found: {file_path}"}
    except OSError as exc:
        return {"error": str(exc)}


def is_path_within_allowed_dirs(
    path: str,
    allowed_dirs: list[str],
    *,
    allow_system_temp: bool,
) -> bool:
    """Return True when a path resolves within one of the allowed directories.

    Sensitive filenames (secrets, credentials, SSH keys, etc.) are always
    denied, even when the parent directory is in the allow-list.
    """
    path = unwrap_agent_file_path(path)
    media = resolve_adk_media_disk_path(path)
    if media is not None:
        path = media

    # Never expose credentials or key material, regardless of directory.
    if is_sensitive_path(path):
        return False
    if media is not None:
        return True

    real_path = normalize_real_path(path)

    # Paths inside the bound session's executor workspace are always allowed
    # (and confined to it) so one session can never read or write another's
    # files there. TestMu scaffolding under /tmp/testmu-* is
    # remapped to the same workspace on code-executor.
    if _path_in_executor_workspace(path):
        return True
    if map_temp_path_to_session_workspace(path) is not None:
        return True

    if allow_system_temp:
        temp_real = normalize_real_path(tempfile.gettempdir())
        if real_path == temp_real or real_path.startswith(temp_real + "/"):
            return True

    for allowed_dir in allowed_dirs:
        allowed_real = normalize_real_path(allowed_dir)
        if real_path == allowed_real or real_path.startswith(allowed_real + "/"):
            return True

    return False


def is_git_directory(path: str, logger: Any) -> bool:  # noqa: ANN401
    """Check whether the path points inside a .git directory."""
    normalized_path = os.path.normpath(path)
    path_parts = normalized_path.split(os.sep)

    if ".git" in path_parts:
        logger.error(
            f"Access denied: Attempted to access .git directory at '{path}'. "
            "Modifications to .git folders are blocked for security reasons."
        )
        return True

    return False


def _apply_line_limits(
    lines: list[str],
    start_index: int,
    has_max_lines: bool,
    max_lines: int,
    enc: Any,  # noqa: ANN401
    max_token_length: int,
    logger: Any,  # noqa: ANN401
    file_path: str,
) -> tuple[list[str], int, int, int, bool, bool]:
    """Apply start_index / max_lines / token limits to a pre-loaded list of lines."""
    lines_read = 0
    total_lines = len(lines)
    content_lines: list[str] = []
    hit_max_limit = False
    hit_token_limit = False
    current_token_count = 0

    for i, line in enumerate(lines):
        if i < start_index:
            continue
        if has_max_lines and lines_read >= max_lines:
            hit_max_limit = True
            continue
        try:
            line_token_count = len(enc.encode(line))
        except Exception as e:
            logger.warning(
                "skipping_line_in_due_to_token_encoding_error",
                i_1=i + 1,
                file_path=file_path,
                error=e,
            )
            continue
        if current_token_count + line_token_count > max_token_length:
            hit_token_limit = True
            continue
        content_lines.append(line)
        lines_read += 1
        current_token_count += line_token_count

    return (
        content_lines,
        total_lines,
        lines_read,
        current_token_count,
        hit_max_limit,
        hit_token_limit,
    )


def read_file_content(
    file_path: str,
    start_index: int,
    has_max_lines: bool,
    max_lines: int,
    enc: Any,  # noqa: ANN401
    *,
    max_token_length: int,
    logger: Any,  # noqa: ANN401
) -> tuple[list[str], int, int, int, bool, bool]:
    """Read file content while enforcing line and token limits."""
    session_name, executor_path = resolve_executor_hosted_path(file_path)
    if session_name is not None:
        result = _file_op("read", {"session_name": session_name, "path": executor_path})
        if "error" in result:
            error_msg = str(result["error"])
            if "not valid utf-8" in error_msg.lower():
                logger.warning("executor_file_read_binary_rejected", path=file_path)
                raise ValueError(error_msg)
            if "not found" in error_msg.lower():
                # Agents routinely probe paths that may not exist (spec files,
                # optional configs) — a missing file is a normal, agent-visible
                # outcome, not a service failure, so do not log it as ERROR.
                logger.warning(
                    "executor_file_read_not_found",
                    path=file_path,
                    error=result["error"],
                )
                raise FileNotFoundError(error_msg)
            logger.error(
                "executor_file_read_failed", path=file_path, error=result["error"]
            )
            raise OSError(error_msg)
        lines = result.get("content", "").splitlines(keepends=True)
        return _apply_line_limits(
            lines,
            start_index,
            has_max_lines,
            max_lines,
            enc,
            max_token_length,
            logger,
            file_path,
        )

    try:
        with open(executor_path, encoding="utf-8") as f:
            lines = f.readlines()
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"File is not valid UTF-8 text (likely binary): {file_path}. "
            "Use the binary/media file read tool instead of read_text_file."
        ) from exc
    return _apply_line_limits(
        lines,
        start_index,
        has_max_lines,
        max_lines,
        enc,
        max_token_length,
        logger,
        file_path,
    )


def write_file(
    file_path: str,
    content: str,
    *,
    is_path_allowed: Any,  # noqa: ANN401
    is_git_directory: Any,  # noqa: ANN401
    beautify_content: Any,  # noqa: ANN401
    encoding: str = "utf-8",
) -> dict[str, Any]:
    """Write text content to a file after policy checks."""
    if not is_path_allowed(file_path):
        if is_sensitive_path(file_path):
            return {
                "error": (
                    "Access denied: credential and env files (e.g. .env, .pem, SSH keys) "
                    "cannot be read or written via file tools. "
                    "Playwright env files under a clone are provisioned by clone_repository."
                )
            }
        return {
            "error": (
                "Access denied: File is outside the allowed directory. "
                "Use an absolute path under the session workspace or clone "
                "(e.g. /workspace/exec/<session>/…/home-app/specs/plan.md); "
                "relative paths like specs/plan.md are rejected."
            )
        }

    if is_git_directory(file_path):
        return {
            "error": "Access denied: Cannot write to .git directory. Modifications to .git folders are blocked for security reasons."
        }

    content_to_write = beautify_content(content)
    if is_testmu_yml_path(file_path):
        content_to_write = normalize_testmu_yml(content_to_write)

    session_name, executor_path, write_error = _resolve_executor_write(file_path)
    if write_error is not None:
        return write_error
    if session_name is not None:
        return _file_op(
            "write",
            {
                "session_name": session_name,
                "path": executor_path,
                "content": content_to_write,
            },
        )

    try:
        os.makedirs(os.path.dirname(executor_path) or ".", exist_ok=True)
        with open(executor_path, "w", encoding=encoding) as f:
            f.write(content_to_write)
        return {"success": True, "path": executor_path}
    except Exception as e:
        return {"error": str(e)}


def edit_file(
    file_path: str,
    search_pattern: str,
    replace_with: str,
    *,
    is_path_allowed: Any,  # noqa: ANN401
    is_git_directory: Any,  # noqa: ANN401
    beautify_content: Any,  # noqa: ANN401
    replace_all: bool = True,
) -> dict[str, Any]:
    """Edit a text file by replacing a string pattern."""
    if not is_path_allowed(file_path):
        return {"error": "Access denied: File is outside the allowed directory."}

    if is_git_directory(file_path):
        return {
            "error": "Access denied: Cannot edit files in .git directory. Modifications to .git folders are blocked for security reasons."
        }

    session_name, executor_path, write_error = _resolve_executor_write(file_path)
    if write_error is not None:
        return write_error
    if session_name is not None:
        if replace_all and not is_testmu_yml_path(file_path):
            # beautify_content is applied on the executor side only for local writes;
            # for executor writes we skip it to avoid importing the formatter there.
            # ponytail: acceptable trade-off — beautify is best-effort formatting only.
            return _file_op(
                "edit",
                {
                    "session_name": session_name,
                    "path": executor_path,
                    "search_pattern": search_pattern,
                    "replace_with": replace_with,
                },
            )
        read_result = _file_op(
            "read", {"session_name": session_name, "path": executor_path}
        )
        if "error" in read_result:
            return {"error": read_result["error"]}
        content = read_result.get("content", "")
        if replace_all:
            replaced = content.replace(search_pattern, replace_with)
        else:
            replaced = content.replace(search_pattern, replace_with, 1)
        new_content = beautify_content(replaced)
        if is_testmu_yml_path(file_path):
            new_content = normalize_testmu_yml(new_content)
        return _file_op(
            "write",
            {
                "session_name": session_name,
                "path": executor_path,
                "content": new_content,
            },
        )

    try:
        with open(executor_path, encoding="utf-8") as f:
            content = f.read()

        if replace_all:
            replaced = content.replace(search_pattern, replace_with)
        else:
            replaced = content.replace(search_pattern, replace_with, 1)
        new_content = beautify_content(replaced)
        if is_testmu_yml_path(file_path):
            new_content = normalize_testmu_yml(new_content)

        with open(executor_path, "w", encoding="utf-8") as f:
            f.write(new_content)

        return {"success": True, "path": executor_path}
    except FileNotFoundError:
        return {"error": f"File not found: {file_path}"}
    except Exception as e:
        return {"error": str(e)}


def delete_file(
    file_path: str,
    *,
    is_path_allowed: Any,  # noqa: ANN401
    is_git_directory: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """Delete a single file after policy checks."""
    if not is_path_allowed(file_path):
        return {"error": "Access denied: File is outside the allowed directory."}

    if is_git_directory(file_path):
        return {
            "error": "Access denied: Cannot delete files in .git directory. Modifications to .git folders are blocked for security reasons."
        }

    session_name, executor_path, write_error = _resolve_executor_write(file_path)
    if write_error is not None:
        return write_error
    if session_name is not None:
        return _file_op("delete", {"session_name": session_name, "path": executor_path})

    try:
        os.remove(executor_path)
        return {"success": True, "path": executor_path}
    except FileNotFoundError:
        return {"error": f"File not found: {file_path}"}
    except IsADirectoryError:
        return {"error": f"Path is a directory, not a file: {file_path}"}
    except Exception as e:
        return {"error": str(e)}


def move_file(
    source_path: str,
    destination_path: str,
    *,
    is_path_allowed: Any,  # noqa: ANN401
    is_git_directory: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """Move or rename a file or directory after policy checks."""
    if not is_path_allowed(source_path) or not is_path_allowed(destination_path):
        return {"error": "Access denied: Path is outside the allowed directory."}

    if is_git_directory(source_path) or is_git_directory(destination_path):
        return {
            "error": "Access denied: Cannot move files in/to .git directory. Modifications to .git folders are blocked for security reasons."
        }

    session_name, executor_path, source_error = _resolve_executor_write(source_path)
    if source_error is not None:
        return source_error
    _, dest_executor_path, dest_error = _resolve_executor_write(destination_path)
    if dest_error is not None:
        return dest_error
    if session_name is not None:
        return _file_op(
            "move",
            {
                "session_name": session_name,
                "source": executor_path,
                "destination": dest_executor_path,
            },
        )

    try:
        shutil.move(executor_path, dest_executor_path)
        return {
            "success": True,
            "source": executor_path,
            "destination": dest_executor_path,
        }
    except Exception as e:
        return {"error": str(e)}


def create_directory(
    directory_path: str,
    *,
    is_path_allowed: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """Create a directory, including any missing parents."""
    if not is_path_allowed(directory_path):
        return {"error": "Access denied: Directory is outside the allowed directory."}

    session_name, executor_path, write_error = _resolve_executor_write(directory_path)
    if write_error is not None:
        return write_error
    if session_name is not None:
        return _file_op("mkdir", {"session_name": session_name, "path": executor_path})

    try:
        os.makedirs(executor_path, exist_ok=True)
        return {"success": True, "path": executor_path}
    except Exception as e:
        return {"error": str(e)}


def search_files(
    directory: str,
    regex_pattern: str,
    *,
    is_path_allowed: Any,  # noqa: ANN401
    logger: Any,  # noqa: ANN401
) -> list[dict[str, str]]:
    """Search recursively for files whose names match a regex."""
    if not is_path_allowed(directory):
        return [{"error": "Access denied: Directory is outside the allowed directory."}]

    logger.info(
        "searching_for_files_in_matching_regex_pattern",
        directory=directory,
        regex_pattern=regex_pattern,
    )

    session_name, executor_path = resolve_executor_hosted_path(directory)
    if session_name is not None:
        return _file_op(
            "search",
            {
                "session_name": session_name,
                "directory": executor_path,
                "regex_pattern": regex_pattern,
            },
        )  # type: ignore[return-value]

    matches: list[dict[str, str]] = []
    for root, _, files in os.walk(executor_path):
        for file in files:
            if re.match(regex_pattern, file):
                matches.append({"path": os.path.join(root, file), "name": file})
    return matches


def list_directory_with_sizes(
    directory_path: str,
    *,
    is_path_allowed: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """List a directory's immediate contents with sizes."""
    if not is_path_allowed(directory_path):
        return {"error": "Access denied: Directory is outside the allowed directory."}

    session_name, executor_path = resolve_executor_hosted_path(directory_path)
    if session_name is not None:
        return _file_op("list", {"session_name": session_name, "path": executor_path})

    try:
        items = []
        for item in os.listdir(executor_path):
            path = os.path.join(executor_path, item)
            size = os.path.getsize(path)
            items.append(
                {
                    "name": item,
                    "path": path,
                    "size": size,
                    "is_dir": os.path.isdir(path),
                }
            )
        return {"items": items}
    except FileNotFoundError:
        return {"error": f"Directory not found: {directory_path}"}
    except Exception as e:
        return {"error": str(e)}


def _render_tree_python(
    directory_path: str,
    max_depth: int | None,
    show_hidden: bool,
) -> str:
    """Render a directory tree without depending on the external ``tree`` binary.

    ponytail: mimics the common subset of `tree`'s default output (entries
    sorted case-insensitively, ``├──``/``└──`` connectors, trailing summary
    line). Sorting/formatting edge cases (e.g. locale-specific ordering) are
    not matched exactly.
    """
    counts = {"dirs": 0, "files": 0}
    lines = [directory_path]

    def _walk(path: str, prefix: str, depth: int) -> None:
        if max_depth is not None and depth > max_depth:
            return
        try:
            entries = sorted(os.scandir(path), key=lambda e: e.name.lower())
        except OSError:
            return
        if not show_hidden:
            entries = [e for e in entries if not e.name.startswith(".")]

        for index, entry in enumerate(entries):
            is_last = index == len(entries) - 1
            lines.append(f"{prefix}{'└── ' if is_last else '├── '}{entry.name}")
            if entry.is_dir(follow_symlinks=False):
                counts["dirs"] += 1
                _walk(entry.path, prefix + ("    " if is_last else "│   "), depth + 1)
            else:
                counts["files"] += 1

    _walk(directory_path, "", 1)
    lines.append("")
    lines.append(
        f"{counts['dirs']} director{'y' if counts['dirs'] == 1 else 'ies'}, "
        f"{counts['files']} file{'' if counts['files'] == 1 else 's'}"
    )
    return "\n".join(lines)


def directory_tree(
    directory_path: str,
    max_depth: int | None = None,
    show_hidden: bool = False,
    *,
    is_path_allowed: Any,  # noqa: ANN401
    logger: Any,  # noqa: ANN401
) -> dict[str, Any]:
    """Generate a visual tree using the system tree command."""
    logger.info(
        "generating_directory_tree_for_max_depth_show_hidden",
        directory_path=directory_path,
        max_depth=max_depth,
        show_hidden=show_hidden,
    )

    if not is_path_allowed(directory_path):
        return {
            "path": directory_path,
            "tree": "",
            "error": "Access denied: Directory is outside the allowed directory.",
        }

    session_name, executor_path = resolve_executor_hosted_path(directory_path)
    if session_name is not None:
        return _file_op(
            "tree",
            {
                "session_name": session_name,
                "path": executor_path,
                "max_depth": max_depth,
                "show_hidden": show_hidden,
            },
        )

    if not os.path.exists(executor_path):
        logger.warning("directory_not_found", directory_path=directory_path)
        return {
            "path": directory_path,
            "tree": "",
            "error": f"Directory not found: {directory_path}",
        }

    if not os.path.isdir(executor_path):
        logger.warning("path_is_not_a_directory", directory_path=directory_path)
        return {
            "path": directory_path,
            "tree": "",
            "error": f"Path is not a directory: {directory_path}",
        }

    if current_session_name() is not None:
        # Browser-media and review clones live on this container, not executor.
        return {
            "path": directory_path,
            "tree": _render_tree_python(executor_path, max_depth, show_hidden),
            "max_depth": max_depth,
            "show_hidden": show_hidden,
        }

    command = ["tree"]
    if max_depth is not None and max_depth > 0:
        command.extend(["-L", str(max_depth)])
    if show_hidden:
        command.append("-a")
    command.append(executor_path)

    result = run_routed_command(command)
    if result.returncode == 0:
        logger.info("successfully_generated_tree_for", directory_path=directory_path)
        return {
            "path": directory_path,
            "tree": result.stdout,
            "max_depth": max_depth,
            "show_hidden": show_hidden,
        }
    if result.returncode == 127:
        logger.warning("tree_command_not_found_falling_back_to_python_implementation")
        return {
            "path": directory_path,
            "tree": _render_tree_python(executor_path, max_depth, show_hidden),
            "max_depth": max_depth,
            "show_hidden": show_hidden,
        }
    logger.error(
        "tree command failed for '%s': %s",
        directory_path,
        result.combined,
        exc_info=True,
    )
    return {
        "path": directory_path,
        "tree": "",
        "error": f"tree command failed: {result.combined}",
    }


_NOT_FOUND_HINT_MAX_ENTRIES = 50
_NOT_FOUND_HINT_MAX_ANCESTORS = 5


def file_not_found_message(file_path: str) -> str:
    """Build a not-found error that helps the agent recover from a bad path.

    A bare "File not found" is a dead end: the model tends to retry the same
    guessed path. Listing the nearest existing ancestor directory grounds it
    in the real layout so it can correct the path instead of hallucinating
    another one (prod: executor_file_read_failed on a guessed
    src/app/not-found.tsx). Works for both local and executor-hosted paths;
    on any listing failure the plain message is returned unchanged.
    """
    _, resolved = resolve_executor_hosted_path(file_path)
    base_message = f"File not found: {file_path}"
    ancestor = os.path.dirname(os.path.normpath(resolved))
    for _ in range(_NOT_FOUND_HINT_MAX_ANCESTORS):
        if not ancestor or ancestor == os.path.dirname(ancestor):
            break
        # Access was already authorized for the requested path at entry; the
        # hint only reveals names of its ancestors within the same workspace.
        listing = list_directory_with_sizes(ancestor, is_path_allowed=lambda path: True)
        if "error" not in listing:
            names = sorted(
                f"{item['name']}/" if item.get("is_dir") else str(item["name"])
                for item in listing.get("items", [])
            )
            shown = names[:_NOT_FOUND_HINT_MAX_ENTRIES]
            suffix = (
                f" ... and {len(names) - len(shown)} more"
                if len(names) > len(shown)
                else ""
            )
            return (
                f"{base_message}. Nearest existing directory is '{ancestor}', "
                f"which contains: [{', '.join(shown)}{suffix}]. "
                "Verify the path with list_files or search_files before reading."
            )
        ancestor = os.path.dirname(ancestor)
    return base_message
