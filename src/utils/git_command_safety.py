"""Git guards shared by every command-line validation policy.

Three policies validate commands independently — ``command_line_strict``
(reviewer agents), ``command_line_allowed_paths`` (issue-to-PR, spec-coder,
discovery, business-rules) and ``command_line_tmp_only`` (api-builder). Each
grew its own copy of the git checks, and the copies drifted: only the strict
policy's ``git clone`` validated a URL at all, and none of them stopped
``git push <url>``, ``git remote set-url`` or the config keys that make git run
a command.

Those guards live here so there is one place to fix. The threat is specific:
code-executor injects a GitHub App installation token through ``GIT_ASKPASS``
for any ``git``/``gh`` command, so anything that repoints a remote or makes git
execute a helper hands that token — write access to every repository in
``ALLOWED_GITHUB_ORGS`` — to whoever chose the URL.
"""

from __future__ import annotations

import re
from collections.abc import Callable

# Config keys that make git execute a command, pull in another config file, or
# repoint a remote. Matched against the key itself or as a section prefix
# ("alias" blocks "alias.st"). All lowercase.
GIT_CONFIG_BLOCKED_KEYS: tuple[str, ...] = (
    "alias",
    "core.alternaterefscommand",
    "core.askpass",
    "core.editor",
    "core.fsmonitor",
    "core.gitproxy",
    "core.hookspath",
    "core.pager",
    "core.sshcommand",
    "credential",
    "diff.external",
    "gpg.program",
    "http.proxy",
    "include",
    "includeif",
    "init.templatedir",
    "pager",
    "protocol",
    "receivepack",
    "sequence.editor",
    "ssh.variant",
    "uploadpack",
)

# Keys of the form "<section>.<arbitrary value>.<variable>", where the middle
# segment is caller-chosen so a plain prefix match is not enough.
GIT_CONFIG_BLOCKED_KEY_PATTERNS: tuple[tuple[str, str], ...] = (
    ("url.", ".insteadof"),
    ("url.", ".pushinsteadof"),
    ("http.", ".proxy"),
    ("filter.", ".clean"),
    ("filter.", ".smudge"),
    ("filter.", ".process"),
    ("diff.", ".textconv"),
    ("diff.", ".command"),
    ("merge.", ".driver"),
    ("remote.", ".url"),
    ("remote.", ".pushurl"),
    ("remote.", ".proxy"),
    ("remote.", ".uploadpack"),
    ("remote.", ".receivepack"),
    ("submodule.", ".url"),
)

# Git global options that relocate what git executes or operates on. They sit
# before the subcommand and start with "-", so a subcommand scanner skips them.
GIT_BLOCKED_GLOBAL_OPTIONS: tuple[str, ...] = (
    "--exec-path",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--upload-pack",
    "--receive-pack",
)

# An argument is treated as a remote URL when it carries one of the transport
# schemes git accepts, or looks like the scp-style "user@host:path" form.
# The scheme list is explicit rather than a generic `\w+://` so a config key
# such as `url.https://example/.insteadOf` is not mistaken for a URL argument
# (that key is handled by the config-key blocklist instead).
GIT_URL_LIKE_RE = re.compile(
    r"^(?:https?|ssh|git|ftps?|file)://|^[^/\s]+@[^/\s]+:", re.IGNORECASE
)


GIT_CONFIG_FLAGS_WITH_VALUES = frozenset(
    {"--file", "-f", "--blob", "--replace-all", "--worktree", "--value"}
)

# Flags that mutate config even with a single positional argument.
GIT_CONFIG_WRITE_FLAGS = frozenset(
    {
        "--add",
        "--replace-all",
        "--unset",
        "--unset-all",
        "--rename-section",
        "--remove-section",
        "--edit",
        "-e",
    }
)


def git_config_positionals(command: list[str]) -> list[str]:
    """Return the positional arguments of a ``git config`` invocation."""
    positionals: list[str] = []
    skip_next = False
    for arg in command[2:]:
        if skip_next:
            skip_next = False
            continue
        if arg in GIT_CONFIG_FLAGS_WITH_VALUES:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        positionals.append(arg)
    return positionals


def is_git_config_write(command: list[str]) -> bool:
    """Return True when this ``git config`` call would change a value.

    ``git config <key>`` and ``git config --get <key>`` only read, which is
    harmless; ``git config <key> <value>`` writes the repository-local config
    even with no explicit ``--local``.
    """
    if any(flag in command for flag in GIT_CONFIG_WRITE_FLAGS):
        return True
    return len(git_config_positionals(command)) >= 2


def is_blocked_git_config_key(key: str) -> bool:
    """Return True when *key* lets git run a command or repoint a remote."""
    key_lower = key.lower()
    for blocked in GIT_CONFIG_BLOCKED_KEYS:
        if key_lower == blocked or key_lower.startswith(blocked + "."):
            return True
    return any(
        key_lower.startswith(prefix) and key_lower.endswith(suffix)
        for prefix, suffix in GIT_CONFIG_BLOCKED_KEY_PATTERNS
    )


def has_blocked_git_global_option(command: list[str]) -> str | None:
    """Return the first blocked git global option in *command*, else None."""
    for arg in command[1:]:
        option = arg.split("=", 1)[0]
        if option in GIT_BLOCKED_GLOBAL_OPTIONS:
            return option
    return None


def git_url_arguments(command: list[str]) -> list[str]:
    """Return every argument of *command* that names a remote URL."""
    return [arg for arg in command[1:] if GIT_URL_LIKE_RE.match(arg)]


def validate_git_remote_urls(
    command: list[str],
    *,
    validate_url: Callable[[str], bool],
    validate_github_org: Callable[[str], bool],
    logger,
) -> bool:
    """Reject any git argument naming a host outside the allow-list.

    ``git clone`` validated its URL in some policies, but ``push``, ``fetch``,
    ``pull``, ``ls-remote`` and ``remote add``/``set-url`` all take a URL
    positionally too. Every argument is checked, whatever the subcommand.
    """
    for arg in git_url_arguments(command):
        if "github.com" in arg and not validate_github_org(arg):
            logger.warning("git_remote_url_org_validation_failed", arg=arg)
            return False
        if not validate_url(arg):
            logger.warning("git_remote_url_not_allowed", arg=arg)
            return False
    return True


def validate_shared_git_guards(
    command: list[str],
    *,
    validate_url: Callable[[str], bool],
    validate_github_org: Callable[[str], bool],
    logger,
) -> bool:
    """Run every shared git guard over *command*.

    Call from each policy's ``_validate_git_commands`` after it has confirmed
    the command is ``git``.
    """
    blocked_option = has_blocked_git_global_option(command)
    if blocked_option is not None:
        logger.warning("git_global_option_not_allowed", option=blocked_option)
        return False

    return validate_git_remote_urls(
        command,
        validate_url=validate_url,
        validate_github_org=validate_github_org,
        logger=logger,
    )
