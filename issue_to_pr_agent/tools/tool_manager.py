"""Tool manager for the Issue-to-PR agent."""

from pathlib import Path

from discovery_agent.tools.github import fetch_github_issue
from spec_agent.tools.openspec_tools import (
    openspec_create_change,
    openspec_get_apply_instructions,
    openspec_get_instructions,
    openspec_get_status,
    openspec_init_project,
    openspec_list_changes,
    openspec_validate_item,
)
from src.config.settings import settings
from src.logging import get_logger
from src.tools import file_system_allowed_paths as filesystem_tools
from src.tools import github_write_allowed_paths as github_tools
from src.tools.async_offload import offload_sync_tool
from src.tools.bundles import (
    agent_utilities_bundle,
    build_combined_skill_toolset,
    combine_tool_bundles,
    filesystem_write_bundle,
    github_write_bundle,
)
from src.tools.command_line_allowed_paths import create_run_command_with_pr_redirect
from src.tools.github_review import (
    create_code_reviewer_access_validator,
    create_review_github_tools,
)

from .dispatch_code_review import trigger_issue_to_pr_ci
from .read_repo_skills import (
    list_repository_skills,
    load_repository_skill,
    load_repository_skill_resource,
)

logger = get_logger(__name__)
_review_reader = create_review_github_tools(create_code_reviewer_access_validator())

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SHARED_SKILLS_DIR = _REPO_ROOT / "src" / "agents" / "skills"
_LOCAL_SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"
_LOCAL_SKILL_NAMES = ["buildwright"]


def get_agent_tools(*, include_slack_surface: bool = True) -> list:
    """Initialize and return the list of tools for the Issue-to-PR agent.

    The agent needs a generic write-capable repository workflow:
    - load hub skills (OpenSpec lifecycle, your-org/v1 spec-directory skills, BuildWright)
      on demand via SkillToolset
    - read the GitHub issue
    - clone the target repository directly (no fork)
    - discover and progressively load any agent skills defined in the repo
    - plan the fix as an OpenSpec change (propose), get approval, apply, verify,
      sync, and archive
    - create a branch
    - inspect and edit files
    - optionally run repository commands
    - push changes
    - create a pull request

    Returns:
        list: Configured tools for issue-driven implementation work.

    """
    run_command = offload_sync_tool(
        create_run_command_with_pr_redirect(
            github_tools.create_pull_request,
            github_tools.update_pull_request_description,
        )
    )

    skill_sources = [
        (
            _SHARED_SKILLS_DIR,
            [
                *settings.OPENSPEC_LIFECYCLE_SKILL_NAMES,
                settings.OPENSPEC_COMMANDS_SKILL_NAME,
                *settings.SPEC_DIRECTORY_SKILL_NAMES,
            ],
        ),
        (_LOCAL_SKILLS_DIR, _LOCAL_SKILL_NAMES),
    ]
    from src.agents.org_skills_sync import register_skill_toolset  # noqa: PLC0415

    skill_toolset = build_combined_skill_toolset(*skill_sources)
    register_skill_toolset(skill_toolset, *skill_sources)

    agent_tools = combine_tool_bundles(
        [skill_toolset],
        github_write_bundle(),
        filesystem_write_bundle(tool_namespace=filesystem_tools),
        [
            offload_sync_tool(fetch_github_issue),
            offload_sync_tool(openspec_init_project),
            offload_sync_tool(openspec_list_changes),
            offload_sync_tool(openspec_create_change),
            offload_sync_tool(openspec_get_status),
            offload_sync_tool(openspec_get_instructions),
            offload_sync_tool(openspec_get_apply_instructions),
            offload_sync_tool(openspec_validate_item),
            run_command,
            offload_sync_tool(list_repository_skills),
            offload_sync_tool(load_repository_skill),
            offload_sync_tool(load_repository_skill_resource),
            offload_sync_tool(trigger_issue_to_pr_ci),
            offload_sync_tool(_review_reader.get_pull_request_diff),
            offload_sync_tool(_review_reader.get_pull_request_reviews),
            offload_sync_tool(_review_reader.get_pull_request_comments),
        ],
        agent_utilities_bundle(include_slack_surface=include_slack_surface),
    )

    try:
        tool_names = [
            getattr(tool, "name", None)
            or getattr(tool, "__name__", None)
            or type(tool).__name__
            for tool in agent_tools
        ]
        logger.info("registering_tools", len=len(tool_names), tool_names=tool_names)
    except Exception as e:
        logger.warning("could_not_log_tool_names", error=e)

    return agent_tools
