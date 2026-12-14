"""Helpers for authenticating `git`/`gh` subprocess calls with App tokens.

Deliberately avoids embedding tokens in remote URLs: a URL-embedded token
persists in `.git/config` and gets echoed by `git remote -v` or in
clone-failure error messages. Instead we inject the token per-invocation via
a `git -c http.extraheader=...` value (never written to disk) or the `gh`
CLI's own `GH_TOKEN` environment variable (read once per process, not
persisted anywhere).
"""

from __future__ import annotations

import base64


def git_auth_header(token: str) -> str:
    """Return the value for `git -c http.extraheader="<value>"`.

    Using `-c http.extraheader` (rather than a token embedded in the remote
    URL) keeps the token out of `.git/config` and out of any URL that might
    be logged on a failed clone/push.
    """
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return f"http.extraheader=AUTHORIZATION: basic {basic}"


def gh_cli_env(token: str, base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a subprocess env dict with `GH_TOKEN` set for one `gh` CLI call.

    Scoped to a single subprocess invocation rather than mutating the
    process-wide environment, since different calls may target repos under
    different GitHub App installations (different tokens).
    """
    env = dict(base_env) if base_env is not None else {}
    env["GH_TOKEN"] = token
    env["GITHUB_TOKEN"] = token
    return env
