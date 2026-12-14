"""A module for initializing and managing agent tools."""

import pathlib

from issue_to_pr_agent.tools.read_repo_skills import (
    list_repository_skills,
    load_repository_skill,
    load_repository_skill_resource,
)
from spec_agent.tools.business_context_tool import fetch_business_context
from src.browser.browser_tool import create_browser_tool
from src.config.settings import settings
from src.cron.tools import list_cron_jobs, run_cron_job, search_cron_jobs
from src.email import get_inbox_tool
from src.logging import get_logger
from src.tools.agent_capability_search import search_agent_capabilities
from src.tools.async_offload import offload_sync_tool
from src.tools.bundles import build_combined_skill_toolset, github_issue_bundle
from src.tools.command_line_allowed_paths import create_run_command_with_pr_redirect
from src.tools.csv_slack_tool import post_file_to_slack
from src.tools.current_date import get_current_date
from src.tools.file_system_allowed_paths import (
    create_directory,
    delete_file,
    directory_tree,
    edit_file,
    move_file,
    read_text_file,
    search_files,
    write_file,
)
from src.tools.html_designer import design_and_publish_html
from src.tools.record_builder_pipeline_stage import record_builder_pipeline_stage
from src.tools.slack_toolkit import (
    slack_create_channel,
    slack_invite_usergroup_members,
    slack_send_message,
)
from src.tools.staged_file_reader import read_staged_file
from src.tools.staged_pdf_image_reader import get_pdf_image
from src.tools.testmu_compat import TESTMU_COMPAT_TOOLS
from src.tools.testmu_mcp import (
    build_testmu_mcp_toolset,
    testmu_check_configuration,
)
from src.utils.ci_shell_routing import apply_ci_shell_routing

from ..memory_storage import get_credentials as _get_credentials_direct
from .capabilities import DiscoveryCapabilities
from .credential_identity import get_credential_sha256
from .credential_memory import (
    credential_key_is_password,
    delete_credential,
    delete_procedure,
    save_credential,
    save_procedure,
    search_procedures,
    update_credential,
    update_procedure,
)
from .github import (
    clone_repository,
    create_branch,
    create_pull_request,
    push_files,
    switch_branch,
    upload_screenshot_to_github,
)
from .github_actions import (
    get_repo_workflow_inputs,
    get_workflow_run_output,
    list_repo_workflows,
    trigger_github_workflow,
    wait_for_workflow_completion,
)
from .mobile import create_mobile_tool
from .performance import create_performance_tool
from .playwright import (
    load_playwright_best_practices,
    run_playwright_script,
    test_debug,
    test_run,
)
from .quality_automation_skills import (
    list_quality_automation_skills,
    load_quality_automation_skill,
    load_quality_automation_skill_resource,
)
from .snapshot import fetch_snapshot
from .spawn_quality_checks import (
    collect_quality_checks_worker,
    spawn_quality_checks_worker,
)

logger = get_logger(__name__)

apply_ci_shell_routing()

# Sync factory result — registered via offload_sync_tool so TestMu /
# code-executor waits never freeze the FastAPI loop (Slack ensure_session).
_run_command_sync = create_run_command_with_pr_redirect(create_pull_request)
run_command = offload_sync_tool(_run_command_sync)


def _resolve_stored_password(key: str) -> str | None:
    """Resolve one test-account password without exposing it to model context."""
    normalized_key = (key or "").strip()
    if not credential_key_is_password(normalized_key):
        return None
    credentials = _get_credentials_direct()
    value = credentials.get(normalized_key)
    return value if isinstance(value, str) and value else None


def _parse_tools_csv(raw: str | None) -> list[str] | None:
    """Parse a comma-separated MCP tool allowlist."""
    if not raw:
        return None
    names = [name.strip() for name in raw.split(",") if name.strip()]
    return names or None


_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_SHARED_SKILLS_DIR = _REPO_ROOT / "src" / "agents" / "skills"
_SKILLS_DIR = pathlib.Path(__file__).resolve().parent.parent / "skills"

PROFILE_FULL = "full"
PROFILE_CI_EXPLORE = "ci_explore"
PROFILE_CI_VERIFY = "ci_verify"

# Host adapter: clone quality-automation and read skills/quality-validator/.
QUALITY_VALIDATOR_SKILL = "quality-validator"

_SKILL_NAMES = [
    "web-discovery",
    "mobile-discovery",
    "bug-search",
    "quality-automation-knowledge",
    QUALITY_VALIDATOR_SKILL,
    "mobile-usability-audit",
    "ui-standards-audit",
    "ui-visual-hierarchy",
    "ui-layout-spacing",
    "ui-typography",
    "ui-color-contrast",
    "ui-components-states",
    "ui-consistency-sweep",
    "ui-depth-separation",
    "ui-imagery-icons",
    "bughunt-post-format",
    "playwright-planner",
    "playwright-generator",
    "playwright-healer",
    "playwright-snapshot",
    "playwright-core",
    "playwright-pom",
    "playwright-cloudflare-turnstile",
    "email-otp",
    "github",
    "credentials",
    "captcha-solving",
    "issue-to-spec-dispatch",
    "testmu-testing",
    "web-quality-verify",
]


def get_agent_tools(*, profile: str = PROFILE_FULL) -> list:
    """Initialize and return a list of tools for the agent.

    This function configures and aggregates all the necessary tools,
    including standard tools and a SkillToolset for dynamic skill instructions.

    FunctionTools that hit the code-executor or other blocking I/O are
    wrapped with :func:`offload_sync_tool` so ADK awaits them on a worker
    thread.

    Returns:
        list: A list of configured tools.

    """
    if profile not in {PROFILE_FULL, PROFILE_CI_EXPLORE, PROFILE_CI_VERIFY}:
        raise ValueError(f"Unknown discovery tool profile: {profile}")
    local_skills = (
        [name for name in _SKILL_NAMES if name != QUALITY_VALIDATOR_SKILL]
        if profile == PROFILE_CI_VERIFY
        else list(_SKILL_NAMES)
    )
    org_skills = settings.DISCOVERY_AGENT_ORG_SKILL_NAMES
    skill_sources = [
        (_SKILLS_DIR, local_skills),
        (_SHARED_SKILLS_DIR, org_skills),
    ]
    # Deferred: org_skills_sync pulls in httpx/GitHub-App-auth deps only needed
    # once an agent actually builds its tools (matches spec_agent /
    # issue_to_pr_agent, which defer the same import for the same reason).
    from src.agents.org_skills_sync import register_skill_toolset  # noqa: PLC0415

    # Each static agent profile registers once so the background org-skills sync
    # can hot-reload its own filtered SkillToolset.
    skill_toolset = build_combined_skill_toolset(*skill_sources)
    register_skill_toolset(skill_toolset, *skill_sources)

    # Toolsets / factory callables — do not offload.
    # github_issue_bundle() already offloads its members, so it's spread here
    # rather than through sync_tools below, to avoid a misleading double-wrap.
    agent_tools: list = [
        skill_toolset,
        create_browser_tool(credential_resolver=_resolve_stored_password),
        *github_issue_bundle(extras=[record_builder_pipeline_stage]),
    ]
    full_sync_tools = [
        get_inbox_tool,
        fetch_business_context,
        clone_repository,
        create_branch,
        switch_branch,
        push_files,
        create_pull_request,
        upload_screenshot_to_github,
        read_text_file,
        search_files,
        write_file,
        edit_file,
        create_directory,
        move_file,
        delete_file,
        directory_tree,
        _run_command_sync,
        create_performance_tool(),
        load_playwright_best_practices,
        run_playwright_script,
        test_run,
        test_debug,
        fetch_snapshot,
        list_cron_jobs,
        search_cron_jobs,
        get_current_date,
        read_staged_file,
        get_pdf_image,
        post_file_to_slack,
        slack_create_channel,
        slack_invite_usergroup_members,
        slack_send_message,
        testmu_check_configuration,
        *TESTMU_COMPAT_TOOLS,
        list_repository_skills,
        load_repository_skill,
        load_repository_skill_resource,
        list_quality_automation_skills,
        load_quality_automation_skill,
        load_quality_automation_skill_resource,
    ]
    web_sync_tools = [
        create_performance_tool(),
        fetch_business_context,
        get_inbox_tool,
        clone_repository,
        create_branch,
        switch_branch,
        push_files,
        create_pull_request,
        upload_screenshot_to_github,
        read_text_file,
        search_files,
        write_file,
        edit_file,
        create_directory,
        move_file,
        delete_file,
        directory_tree,
        _run_command_sync,
        run_playwright_script,
        get_current_date,
        read_staged_file,
        get_pdf_image,
    ]
    sync_tools = {
        PROFILE_FULL: web_sync_tools,
        PROFILE_CI_EXPLORE: web_sync_tools,
        PROFILE_CI_VERIFY: web_sync_tools,
    }[profile]
    agent_tools.extend(offload_sync_tool(tool) for tool in sync_tools)

    direct_tools = [
        list_repo_workflows,
        get_repo_workflow_inputs,
        trigger_github_workflow,
        wait_for_workflow_completion,
        get_workflow_run_output,
        save_credential,
        update_credential,
        delete_credential,
        get_credential_sha256,
        save_procedure,
        update_procedure,
        delete_procedure,
        search_procedures,
        run_cron_job,
        design_and_publish_html,
        search_agent_capabilities,
    ]
    initial_direct = [
        search_procedures,
        search_agent_capabilities,
    ]
    if profile == PROFILE_CI_VERIFY:
        initial_direct.insert(0, trigger_github_workflow)
    if profile in {PROFILE_FULL, PROFILE_CI_EXPLORE}:
        initial_direct.append(spawn_quality_checks_worker)
        initial_direct.append(collect_quality_checks_worker)
    if profile == PROFILE_FULL:
        initial_direct.extend(
            [
                list_repo_workflows,
                get_repo_workflow_inputs,
                trigger_github_workflow,
                wait_for_workflow_completion,
                get_workflow_run_output,
                save_credential,
                update_credential,
                delete_credential,
                get_credential_sha256,
                save_procedure,
                update_procedure,
                delete_procedure,
                run_cron_job,
                design_and_publish_html,
            ]
        )
    agent_tools.extend(initial_direct)

    def name(tool):
        return getattr(tool, "name", None) or getattr(tool, "__name__", "")

    initial_names = {name(tool) for tool in agent_tools}
    explore_omit = {trigger_github_workflow} if profile == PROFILE_CI_EXPLORE else set()
    optional = [
        offload_sync_tool(tool)
        for tool in full_sync_tools
        if name(tool) not in initial_names
    ]
    optional.extend(
        tool
        for tool in direct_tools
        if tool not in initial_direct and tool not in explore_omit
    )
    agent_tools.append(
        DiscoveryCapabilities(
            optional,
            [
                lambda: create_mobile_tool(
                    credential_resolver=_resolve_stored_password
                ),
                lambda: build_testmu_mcp_toolset(
                    tool_filter=_parse_tools_csv(settings.TESTMU_MCP_TOOLS)
                ),
            ],
        )
    )

    try:
        tool_names = [
            getattr(tool, "name", getattr(tool, "__name__", repr(tool)))
            for tool in agent_tools
        ]
        logger.info("registering_tools", len=len(tool_names), tool_names=tool_names)
    except Exception as e:
        logger.warning("could_not_log_tool_names", error=e)

    return agent_tools
