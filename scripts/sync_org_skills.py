#!/usr/bin/env python3
"""Sync pinned skills from your-org/org-skills into src/agents/skills/.

Manual one-shot entrypoint. Production also runs the same sync on a background
daemon thread (see ``src.agents.org_skills_sync``). Prefer GitHub App auth;
falls back to ``gh`` for local use. Do not hand-edit synced trees — bump the
lock ref and re-run (or wait for the background syncer).
"""

from __future__ import annotations

import sys
from pathlib import Path

# Allow running as ``python scripts/sync_org_skills.py`` from repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.agents.org_skills_sync import sync_org_skills_from_lock  # noqa: E402


def main() -> int:
    synced = sync_org_skills_from_lock()
    for name in synced:
        print(f"synced {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
