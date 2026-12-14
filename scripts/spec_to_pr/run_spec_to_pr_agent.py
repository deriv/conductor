"""Dedicated Spec-to-PR GitHub Actions entrypoint."""

from __future__ import annotations

import os
import sys

from scripts.issue_to_pr.run_issue_to_pr_agent import (
    finalize_if_archived,
)
from scripts.issue_to_pr.run_issue_to_pr_agent import (
    main as _run_shared_agent,
)


def main() -> None:
    """Run only the FEATURE_PATH-based Spec-to-PR mode of the shared orchestrator."""
    if "--finalize-if-archived" in sys.argv:
        finalize_if_archived()
        return
    if not os.getenv("FEATURE_PATH", "").strip():
        raise RuntimeError("FEATURE_PATH is required for Spec-to-PR runs.")
    _run_shared_agent()


if __name__ == "__main__":
    main()
