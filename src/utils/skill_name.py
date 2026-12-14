"""Skill-name validation shared by ``src.tools.bundles`` and ``src.agents.org_skills_sync``.

A standalone leaf module (no project-internal imports) so both call sites can
import the same pattern without a circular import: ``org_skills_sync`` imports
from ``bundles`` (``_apply_skill_placeholders``), and ``bundles`` is imported
by agent ``tool_manager`` modules that also import ``org_skills_sync``.
"""

import re

# One or more kebab-case segments joined by ``/`` (nested skill dirs).
# Rejects ``..``, absolute paths, spaces, and other unsafe characters.
_SKILL_SEGMENT_RE = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_SKILL_NAME_RE = re.compile(rf"^{_SKILL_SEGMENT_RE}(?:/{_SKILL_SEGMENT_RE})*$")


def is_safe_skill_name(name: str) -> bool:
    """Reject path traversal / unsafe filesystem characters in a skill name.

    Skill names sourced from settings (env-configurable ``*_ORG_SKILL_NAMES``
    lists) or agent ``_SKILL_NAMES`` are joined onto a filesystem path before
    being read from disk; this guards that join against ``../`` and similar
    payloads while allowing nested dirs like ``mobile-app/mobile-app-signup``.
    """
    return bool(name) and _SKILL_NAME_RE.fullmatch(name) is not None
