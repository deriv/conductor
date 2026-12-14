"""Working-directory guards shared by command-line ADK tools."""

from __future__ import annotations

import os

_GIT_SUBCOMMANDS_WITHOUT_REPOSITORY = frozenset(
    {"clone", "config", "ls-remote", "version"}
)
_GIT_GLOBAL_OPTIONS_WITH_VALUE = frozenset(
    {"-c", "-C", "--config-env", "--git-dir", "--namespace", "--work-tree"}
)


def repository_working_directory_error(
    command: list[str], working_directory: str | None
) -> str | None:
    """Return a targeted error for repo-scoped ``git`` without a cwd.

    Code-executor otherwise defaults to the per-session workspace root. Clones
    live in child directories of that root, so commands such as ``git status``
    fail with a misleading "not a git repository" error unless the caller
    supplies the clone path.
    """
    if working_directory or not command or os.path.basename(command[0]) != "git":
        return None

    subcommand: str | None = None
    explicit_git_cwd = False
    skip_next = False
    for arg in command[1:]:
        if skip_next:
            skip_next = False
            continue
        if arg in _GIT_GLOBAL_OPTIONS_WITH_VALUE:
            if arg == "-C":
                explicit_git_cwd = True
            skip_next = True
            continue
        if arg.startswith("--git-dir=") or arg.startswith("--work-tree="):
            explicit_git_cwd = True
            continue
        if arg.startswith("-"):
            continue
        subcommand = arg
        break

    if (
        explicit_git_cwd
        or subcommand is None
        or subcommand in _GIT_SUBCOMMANDS_WITHOUT_REPOSITORY
    ):
        return None

    return (
        f"Error: Repository-scoped command 'git {subcommand}' requires "
        "working_directory. Pass the repository path returned by clone_repository."
    )
