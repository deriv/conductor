"""Load prompt configuration for the slack orchestrator agent.

Template variables
------------------
The YAML file supports the following placeholders inside ``agent_instruction``
(and optional read-only string fields), resolved at load time:

``{CONDUCTOR_IDENTITY}``
    Replaced with curated Conductor self-awareness copy from ``conductor_identity.md``
    next to this module.

``{AGENT_TEAM_ROSTER}``
    Replaced with the Markdown-formatted "Your Team of Engineers" section
    rendered by :func:`src.config.agent_registry.build_orchestrator_team_section`.
    Adding a new agent to ``src/config/agent_registry.py`` automatically updates
    this section without manual YAML edits.

``{CRON_AGENT_IDS}``
    Replaced with a bullet list of valid ``agent_id`` values derived from
    ``settings.CRON_AGENT_MODULES``.  This keeps the cron tool's allowlist
    in sync with the scheduler configuration automatically.
"""

from pathlib import Path

import yaml

from src.agents.schemas import AgentPrompt as _BaseAgentPrompt
from src.config.agent_registry import (
    build_cron_agent_ids_list,
    build_orchestrator_team_section,
    build_unavailable_agents_section,
)
from src.logging import get_logger

logger = get_logger(__name__)

_IDENTITY_PLACEHOLDER = "{CONDUCTOR_IDENTITY}"
_TEAM_ROSTER_PLACEHOLDER = "{AGENT_TEAM_ROSTER}"
_CRON_AGENT_IDS_PLACEHOLDER = "{CRON_AGENT_IDS}"
_UNAVAILABLE_AGENTS_PLACEHOLDER = "{UNAVAILABLE_AGENTS}"
_IDENTITY_FILE = Path(__file__).with_name("conductor_identity.md")

_READ_ONLY_STRING_FIELDS = (
    "read_only_intro",
    "read_only_delegation_protocol",
    "read_only_important_notes",
    "read_only_environment_protection",
    "read_only_managerial_guidelines",
    "read_only_mandatory_workflow",
)


class AgentPrompt(_BaseAgentPrompt):
    """Orchestrator agent prompt — extends base with read-only template sections."""

    # Optional read-only prompt templates
    read_only_intro: str | None = None
    read_only_delegation_protocol: str | None = None
    read_only_important_notes: str | None = None
    read_only_environment_protection: str | None = None
    read_only_managerial_guidelines: str | None = None
    read_only_mandatory_workflow: str | None = None


def _load_conductor_identity() -> str:
    """Load curated Conductor identity markdown (openspec: add-conductor-self-awareness)."""
    return _IDENTITY_FILE.read_text(encoding="utf-8").strip()


def _inject_placeholders(
    text: str, *, identity: str, roster: str | None, cron_ids: str | None
) -> str:
    """Replace known orchestrator prompt placeholders in ``text``."""
    if _IDENTITY_PLACEHOLDER in text:
        text = text.replace(_IDENTITY_PLACEHOLDER, identity)
    if roster is not None and _TEAM_ROSTER_PLACEHOLDER in text:
        text = text.replace(_TEAM_ROSTER_PLACEHOLDER, roster)
    if cron_ids is not None and _CRON_AGENT_IDS_PLACEHOLDER in text:
        text = text.replace(_CRON_AGENT_IDS_PLACEHOLDER, cron_ids)
    if _UNAVAILABLE_AGENTS_PLACEHOLDER in text:
        text = text.replace(
            _UNAVAILABLE_AGENTS_PLACEHOLDER, build_unavailable_agents_section()
        )
    return text


def load_slack_orchestrator_prompt(file_path: Path) -> AgentPrompt:
    """Load agent prompt from YAML file and resolve template variables.

    Replaces ``{CONDUCTOR_IDENTITY}``, ``{AGENT_TEAM_ROSTER}``, and
    ``{CRON_AGENT_IDS}`` in ``agent_instruction`` (and any read-only string
    fields that contain those placeholders).

    Args:
        file_path: Path to the YAML prompt file.

    Returns:
        AgentPrompt instance with all template variables resolved.

    """
    with open(file_path, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    instruction: str = data.get("agent_instruction", "")
    identity = _load_conductor_identity()
    roster: str | None = None
    cron_ids: str | None = None

    needs_roster = _TEAM_ROSTER_PLACEHOLDER in instruction or any(
        isinstance(data.get(field), str) and _TEAM_ROSTER_PLACEHOLDER in data[field]
        for field in _READ_ONLY_STRING_FIELDS
    )
    if needs_roster:
        roster = build_orchestrator_team_section()
        logger.info(
            "orchestrator_prompt_agent_team_roster_injected",
            placeholder=_TEAM_ROSTER_PLACEHOLDER,
        )

    needs_cron = _CRON_AGENT_IDS_PLACEHOLDER in instruction or any(
        isinstance(data.get(field), str) and _CRON_AGENT_IDS_PLACEHOLDER in data[field]
        for field in _READ_ONLY_STRING_FIELDS
    )
    if needs_cron:
        from src.config.settings import settings as _settings

        cron_ids = build_cron_agent_ids_list(_settings.CRON_AGENT_MODULES)
        logger.info(
            "orchestrator_prompt_cron_agent_ids_injected",
            placeholder=_CRON_AGENT_IDS_PLACEHOLDER,
        )

    if _IDENTITY_PLACEHOLDER in instruction or any(
        isinstance(data.get(field), str) and _IDENTITY_PLACEHOLDER in data[field]
        for field in _READ_ONLY_STRING_FIELDS
    ):
        logger.info(
            "orchestrator_prompt_conductor_identity_injected",
            placeholder=_IDENTITY_PLACEHOLDER,
        )

    data["agent_instruction"] = _inject_placeholders(
        instruction, identity=identity, roster=roster, cron_ids=cron_ids
    )
    for field in _READ_ONLY_STRING_FIELDS:
        value = data.get(field)
        if isinstance(value, str) and (
            _IDENTITY_PLACEHOLDER in value
            or _TEAM_ROSTER_PLACEHOLDER in value
            or _CRON_AGENT_IDS_PLACEHOLDER in value
        ):
            data[field] = _inject_placeholders(
                value, identity=identity, roster=roster, cron_ids=cron_ids
            )

    return AgentPrompt(**data)
