"""Hub CI vs conductor-server execution routing.

**conductor-server** (Slack and hub CI jobs): shell commands and session-scoped file
I/O go through the code-executor service (``CODE_EXECUTOR_URL`` must be set).
Hub workflows enqueue work onto the ci_browser poller; they do not run tools
on the GitHub Actions runner.

``*_CI_MODE`` only selects unattended prompt text (post the review, do not
ask).
"""

from __future__ import annotations

import os

_HUB_CI_MODE_VARS = (
    "ISSUE_TO_PR_CI_MODE",
    "CODE_REVIEWER_CI_MODE",
    "SECURITY_REVIEWER_CI_MODE",
)

_TRUE = frozenset({"1", "true", "yes", "on"})


def reset_ci_shell_routing() -> None:
    """No-op kept for test fixtures; routing no longer rebinds modules."""
    return


def is_hub_ci_mode() -> bool:
    """Return True when any hub workflow CI mode env var is active."""
    return any(
        os.getenv(name, "").strip().lower() in _TRUE for name in _HUB_CI_MODE_VARS
    )


def apply_ci_shell_routing() -> None:
    """No-op: hub CI jobs use the code-executor, same as Slack.

    Kept so dispatch scripts can still call it at import/startup.
    """
    return
