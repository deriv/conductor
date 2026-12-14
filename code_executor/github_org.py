"""Resolve which GitHub organization a `git`/`gh` command targets.

Used by ``main.py`` to pick which per-org installation token to mint before
running a command — an installation token is only valid for its own org
(design decision D5). Only looks at URL-shaped or ``--repo``/``-R`` values,
never arbitrary positional args (e.g. commit messages), to avoid minting
against unrelated strings that happen to contain a slash. ``--owner`` on
``gh search`` (and similar) is an explicit org hint and is allowed.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404

_OWNER_REPO_RE = re.compile(
    r"(?:git@github\.com:|ssh://git@github\.com/|https://github\.com/)?"
    r"(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
_ORG_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _owner_from_slug(slug: str) -> str | None:
    match = _OWNER_REPO_RE.match(slug.strip())
    return match.group("owner") if match else None


def _org_from_owner_flag(value: str) -> str | None:
    """Return a bare org name from ``gh ... --owner <org>`` (not owner/repo)."""
    trimmed = value.strip()
    if not trimmed or "/" in trimmed:
        return None
    return trimmed if _ORG_NAME_RE.fullmatch(trimmed) else None


def _owner_from_origin_remote(cwd: str) -> str | None:
    try:
        result = subprocess.run(  # nosec B603 B607 - fixed argv, no shell
            ["git", "remote", "get-url", "origin"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return _owner_from_slug(result.stdout.strip())


def resolve_org(
    command: list[str],
    cwd: str | None,
    *,
    env_hint: dict[str, str] | None = None,
) -> str | None:
    """Best-effort resolution of the GitHub org a command will talk to."""
    if not command:
        return None

    cmd_name = command[0]

    if cmd_name == "gh":
        for i, arg in enumerate(command):
            if arg in ("--repo", "-R") and i + 1 < len(command):
                owner = _owner_from_slug(command[i + 1])
                if owner:
                    return owner
            if arg == "--owner" and i + 1 < len(command):
                org = _org_from_owner_flag(command[i + 1])
                if org:
                    return org
        if len(command) >= 4 and command[1:3] == ["repo", "clone"]:
            owner = _owner_from_slug(command[3])
            if owner:
                return owner
        for arg in command:
            if "github.com" in arg:
                owner = _owner_from_slug(arg)
                if owner:
                    return owner
        # ponytail: gh project item-edit has no --owner; callers pass GITHUB_TARGET_ORG
        hinted = (env_hint or {}).get("GITHUB_TARGET_ORG", "").strip()
        if hinted:
            return hinted
        return None

    if cmd_name == "git":
        for arg in command:
            if "github.com" in arg:
                owner = _owner_from_slug(arg)
                if owner:
                    return owner
        return _owner_from_origin_remote(cwd) if cwd else None

    return None
