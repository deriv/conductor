"""Guard against a stale ``CRON_ALLOWED_MODULE_PREFIXES`` example override.

Settings-level defaults in ``src/config/settings.py`` already keep
``CRON_AGENT_MODULES`` and ``CRON_ALLOWED_MODULE_PREFIXES`` in sync. When
``.env.example`` sets both, this test checks the example does not drift:
``adk_server._build_cron_agent_registry`` silently refuses a module whose
prefix is missing from the allowlist.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _agent_modules_and_prefixes_from_env_example() -> tuple[dict[str, str], list[str]]:
    text = (_REPO_ROOT / ".env.example").read_text()
    modules_match = re.search(r"^CRON_AGENT_MODULES=(.+)$", text, re.MULTILINE)
    prefixes_match = re.search(
        r"^CRON_ALLOWED_MODULE_PREFIXES=(.+)$", text, re.MULTILINE
    )
    assert modules_match and prefixes_match
    modules = json.loads(modules_match.group(1).strip("'\""))
    prefixes = [p for p in prefixes_match.group(1).split(",") if p]
    return modules, prefixes


def _assert_every_module_has_an_allowed_prefix(
    modules: dict[str, str], prefixes: list[str]
) -> None:
    unmatched = {
        agent_id: import_path
        for agent_id, import_path in modules.items()
        if not any(import_path.startswith(p) for p in prefixes)
    }
    assert not unmatched, (
        "CRON_AGENT_MODULES entries missing from CRON_ALLOWED_MODULE_PREFIXES "
        f"(adk_server._build_cron_agent_registry will silently refuse to load "
        f"them): {unmatched}"
    )


def test_settings_cron_prefixes_cover_agent_modules() -> None:
    from src.config.settings import settings

    _assert_every_module_has_an_allowed_prefix(
        settings.CRON_AGENT_MODULES, list(settings.cron_allowed_module_prefixes)
    )


def test_env_example_module_prefixes_cover_agent_modules() -> None:
    text = (_REPO_ROOT / ".env.example").read_text()
    modules_match = re.search(r"^CRON_AGENT_MODULES=(.+)$", text, re.MULTILINE)
    prefixes_match = re.search(
        r"^CRON_ALLOWED_MODULE_PREFIXES=(.+)$", text, re.MULTILINE
    )
    if not (modules_match and prefixes_match):
        pytest.skip(
            "CRON_AGENT_MODULES/CRON_ALLOWED_MODULE_PREFIXES not set in .env.example"
        )
    modules, prefixes = _agent_modules_and_prefixes_from_env_example()
    _assert_every_module_has_an_allowed_prefix(modules, prefixes)
