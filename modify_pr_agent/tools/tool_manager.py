"""Tool manager for the Modify PR agent.

Reuses Spec-based Coder's full coding/verification toolset, then adds the
Issue-to-PR OpenSpec Propose pieces Spec Coder deliberately omits
(``openspec_create_change``) plus repository skill discovery / BuildWright.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

from spec_agent.tools.openspec_tools import openspec_create_change
from spec_coder_agent.tools.tool_manager import get_agent_tools as get_spec_coder_tools
from src.logging import get_logger
from src.tools.async_offload import offload_sync_tool
from src.tools.bundles import combine_tool_bundles

logger = get_logger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ISSUE_TO_PR_SKILLS_DIR = _REPO_ROOT / "issue_to_pr_agent" / "skills"
_BUILDWRIGHT_SKILL_NAMES = ["buildwright"]
_READ_REPO_SKILLS_PATH = (
    _REPO_ROOT / "issue_to_pr_agent" / "tools" / "read_repo_skills.py"
)


def _load_read_repo_skills() -> ModuleType:
    """Load read_repo_skills without executing issue_to_pr_agent.__init__."""
    spec = importlib.util.spec_from_file_location(
        "modify_pr_agent._read_repo_skills",
        _READ_REPO_SKILLS_PATH,
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load repo skills from {_READ_REPO_SKILLS_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def get_agent_tools(**kwargs) -> list:
    """Compose Modify PR tools: Spec Coder + Propose + repo skills.

    ``kwargs`` are forwarded to Spec Coder's ``get_agent_tools`` so CI-lean
    drops (PostHog / GitHub Project / Slack surface) still apply.
    """
    # Merge skills into Spec Coder's one toolset. Separate SkillToolsets emit
    # duplicate list/load function names, rejected by model providers.
    additional_sources = list(kwargs.pop("additional_skill_sources", ()))
    additional_sources.append((_ISSUE_TO_PR_SKILLS_DIR, list(_BUILDWRIGHT_SKILL_NAMES)))
    base = get_spec_coder_tools(additional_skill_sources=additional_sources, **kwargs)
    repo_skills = _load_read_repo_skills()

    extras = [
        offload_sync_tool(openspec_create_change),
        offload_sync_tool(repo_skills.list_repository_skills),
        offload_sync_tool(repo_skills.load_repository_skill),
        offload_sync_tool(repo_skills.load_repository_skill_resource),
    ]
    agent_tools = combine_tool_bundles(base, extras)
    try:
        tool_names = [
            getattr(tool, "name", None)
            or getattr(tool, "__name__", None)
            or type(tool).__name__
            for tool in agent_tools
        ]
        logger.info(
            "modify_pr_registering_tools",
            len=len(tool_names),
            tool_names=tool_names,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("modify_pr_could_not_log_tool_names", error=exc)
    return agent_tools
