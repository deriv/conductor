"""Shared helper for cloning a GitHub PR's head commit into a local directory.

Uses GitHub's `refs/pull/<n>/head` ref, which is fetchable from the base
repository for both same-repo and fork-originated PRs. This avoids having to
special-case forks or resolve a branch name/SHA into a `git clone --branch`
target — `--branch` does not reliably accept raw commit SHAs, and a plain
`git clone` without a ref checks out the default branch, not the PR.

The GitHub token is never embedded in the clone URL or passed as a process
argument (both are visible to other local users via `ps`/`/proc/<pid>/cmdline`).
Instead it is supplied to git through `GIT_ASKPASS`: a throwaway helper script
reads the token from an environment variable at runtime and prints it to
stdout when git asks for a password, so the token only ever travels through
the process environment (visible only to the same user / root), never argv.
"""

from __future__ import annotations

import os
import stat
import subprocess  # nosec B404
import tempfile

_TOKEN_REDACTED = "***"  # nosec B105 — redaction placeholder, not a credential
_ASKPASS_TOKEN_ENV = "GIT_ASKPASS_TOKEN"  # nosec B105 — env var name, not a credential
_ASKPASS_SCRIPT = """#!/bin/sh
case "$1" in
    Username*) echo "x-access-token" ;;
    *) echo "$GIT_ASKPASS_TOKEN" ;;
esac
"""


def _scrub(text: str, token: str) -> str:
    return text.replace(token, _TOKEN_REDACTED) if token else text


def _credential_env(token: str, askpass_path: str) -> dict[str, str]:
    return {
        **os.environ,
        "GIT_ASKPASS": askpass_path,
        _ASKPASS_TOKEN_ENV: token,
        "GIT_TERMINAL_PROMPT": "0",
    }


def clone_pr_head(
    *,
    token: str,
    repository: str,
    pr_number: int,
    dest_dir: str,
    timeout: int = 120,
) -> str:
    """Shallow-clone *repository* into *dest_dir* and check out the PR head.

    *dest_dir* must not already exist (git creates it). Returns "" on success,
    or a token-scrubbed error summary on failure — the token is never included
    in the returned message, so it is safe to log.
    """
    clone_url = f"https://github.com/{repository}.git"

    fd, askpass_path = tempfile.mkstemp(prefix="git-askpass-", suffix=".sh")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(_ASKPASS_SCRIPT)
        os.chmod(askpass_path, stat.S_IRWXU)  # owner-only rwx
        env = _credential_env(token, askpass_path)

        try:
            subprocess.run(  # noqa: S603  # nosec B603 B607 — fixed argv, no shell
                ["git", "clone", "--depth=1", "--no-checkout", clone_url, dest_dir],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
                env=env,
            )
            subprocess.run(  # noqa: S603  # nosec B603 B607 — fixed argv, no shell
                ["git", "fetch", "--depth=1", "origin", f"pull/{pr_number}/head"],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
                cwd=dest_dir,
                env=env,
            )
            subprocess.run(  # noqa: S603  # nosec B603 B607 — fixed argv, no shell
                ["git", "checkout", "FETCH_HEAD"],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=True,
                cwd=dest_dir,
                env=env,
            )
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            subcmd = exc.cmd[1] if len(exc.cmd) > 1 else str(exc.cmd[0])
            return _scrub(f"git {subcmd} failed: {stderr[:300]}", token)
        except subprocess.TimeoutExpired:
            return f"git clone/checkout timed out after {timeout}s"
        except Exception as exc:  # noqa: BLE001
            return _scrub(str(exc)[:300], token)
        return ""
    finally:
        try:
            os.remove(askpass_path)
        except OSError:
            pass
