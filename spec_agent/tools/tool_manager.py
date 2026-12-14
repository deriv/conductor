"""Tool manager for the spec agent (OpenSpec Planner)."""

from pathlib import Path

# Leaf tool modules only (no import of spec_coder_agent.tools.tool_manager, which
# imports back into spec_agent.tools — avoids a circular import). The Planner needs
# these to validate mockup/design.md components and auth contracts against the same
# reality the Coder discovers at Apply time, instead of guessing at plan time.
from discovery_agent.tools.credential_memory import (
    delete_credential,
    delete_procedure,
    save_credential,
    save_procedure,
    search_procedures,
    update_credential,
    update_procedure,
)
from spec_coder_agent.tools.design_system_components_tool import (
    list_design_system_components,
)
from src.browser.browser_tool import create_browser_tool
from src.config.settings import settings
from src.email import get_inbox_tool
from src.logging import get_logger
from src.tools.async_offload import offload_sync_tool
from src.tools.bundles import (
    agent_utilities_bundle,
    api_discovery_bundle,
    build_combined_skill_toolset,
    combine_tool_bundles,
    filesystem_write_bundle,
    github_issue_bundle,
    github_project_bundle,
    github_write_bundle,
)
from src.tools.github_write_allowed_paths import (
    create_pull_request as _create_pull_request,
)
from src.tools.github_write_allowed_paths import search_repositories
from src.tools.home_openapi_tool import fetch_home_core_openapi
from src.tools.record_pr_link_on_issue import (
    claiming_fetch_github_issue,
    record_pr_link_on_issue,
)
from src.tools.visual_acceptance_tools import (
    export_figma_baseline,
    validate_visual_acceptance_contract,
)
from src.tools.visual_diff_tools import (
    compare_computed_styles,
    compare_screenshots,
)
from src.tools.website_asset_tools import (
    discover_website_assets,
    download_website_assets,
    rewrite_asset_references,
)
from src.tools.xano_files_kb import PARAMETERIZED_TOOLS as XANO_KB_TOOLS
from src.utils.issue_to_pr_ci_mode import is_ci_mode
from system_analysis_agent.tools.service_dependency_tools import (
    service_dependency_find,
    service_dependency_get_dependencies,
    service_dependency_get_dependents,
    service_dependency_stats,
)

from .artifact_bundle import openspec_write_artifacts
from .business_context_tool import fetch_business_context
from .design_system_tool import fetch_design_system_guide
from .openspec_tools import (
    openspec_create_change,
    openspec_get_apply_instructions,
    openspec_get_instructions,
    openspec_get_status,
    openspec_init_project,
    openspec_list_changes,
    openspec_validate_item,
)
from .service_repo_registry_tools import (
    service_repo_registry_lookup,
    service_repo_registry_upsert,
)

logger = get_logger(__name__)


def create_pull_request(
    repository: str,
    base: str = "",
    head: str = "",
    title: str = "",
    body: str = "",
) -> str:
    """Create a same-repo spec PR as a draft so it cannot merge before Apply."""
    return _create_pull_request(
        repository, base=base, head=head, title=title, body=body, draft=True
    )


_REPO_ROOT = Path(__file__).resolve().parents[2]
_SHARED_SKILLS_DIR = _REPO_ROOT / "src" / "agents" / "skills"
_SPEC_AGENT_SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"
_DISCOVERY_SKILLS_DIR = _REPO_ROOT / "discovery_agent" / "skills"
_MULTI_REPO_SKILL_NAMES = [
    "openspec-split-by-service",
    "openspec-deliver-multi-repo",
    "service-repo-registry",
    "openspec-content-research-spec",
]
_GRILLING_SKILL_NAMES = ["spec-grilling"]
_EMAIL_OTP_SKILL_NAMES = ["email-otp"]
_WEB_DISCOVERY_SKILL_NAMES = ["web-discovery"]


def _parse_tools_csv(raw: str) -> list[str] | None:
    names = [part.strip() for part in raw.split(",") if part.strip()]
    return names or None


def _build_posthog_bundles() -> list:
    from src.tools.posthog_mcp import build_posthog_mcp_toolset  # noqa: PLC0415

    bundles: list = []
    for version, raw_tools in (
        (1, settings.POSTHOG_MCP_V1_TOOLS),
        (2, settings.POSTHOG_MCP_V2_TOOLS),
    ):
        tool_filter = _parse_tools_csv(raw_tools)
        if tool_filter is None:
            continue
        toolset = build_posthog_mcp_toolset(
            tool_filter=tool_filter,
            version=version,
        )
        if toolset is not None:
            bundles.append([toolset])
    return bundles


def get_agent_tools(  # noqa: PLR0913
    *,
    include_org_skills: bool = True,
    include_openspec_skills: bool = True,
    include_openspec_commands_skill: bool = True,
    include_service_dependency_guide: bool = True,
    include_multi_repo_skills: bool | None = None,
    include_grilling_skill: bool | None = None,
    include_openspec_tools: bool = True,
    include_design_system_tool: bool = True,
    include_home_openapi_tool: bool = True,
    include_xano_kb_tools: bool = True,
    include_business_context_tool: bool = True,
    include_website_asset_tools: bool = True,
    include_visual_diff_tools: bool = True,
    include_service_dependency_graph: bool = True,
    include_service_repo_registry: bool | None = None,
    include_browser_tool: bool = True,
    include_api_discovery_tools: bool = True,
    include_email_otp: bool = True,
    include_web_discovery_skill: bool = True,
    include_credential_memory: bool = True,
    include_posthog: bool | None = None,
    include_figma: bool | None = None,
    include_github_project_tools: bool = True,
    include_slack_surface: bool = True,
) -> list:
    """Compose Planner tools via include_* flags (settings-driven skill names).

    Unattended Issue-to-Spec / Spec-to-PR clones pass CI defaults from
    ``src.utils.spec_ci_unattended.SPEC_AGENT_CI_TOOL_KWARGS`` — edit that
    dict to drop or keep a tool for those jobs. Slack ``root_agent`` uses
    these function defaults.

    Shared skills load from ``src/agents/skills`` (never ``.pi/skills``);
    that includes the your-org/v1 skills from ``settings.SPEC_DIRECTORY_SKILL_NAMES``.
    Agent-local skills load from ``spec_agent/skills`` (e.g. ``spec-grilling``).
    Multi-repo delivery skills default off via
    ``settings.SPEC_AGENT_INCLUDE_MULTI_REPO_SKILLS``. The ``spec-grilling``
    discovery skill defaults on via ``settings.SPEC_AGENT_INCLUDE_GRILLING_SKILL``,
    but is excluded when ``include_grilling_skill`` is false (the CI clone
    passes that) and when ``is_ci_mode()`` is true *and* the caller left the
    flag as ``None``. ci_browser jobs do not set ``ISSUE_TO_PR_CI_MODE`` on
    conductor-server, so grilling exclusion for those jobs is the CI clone
    kwargs, not ``is_ci_mode()``.

    Like ``include_multi_repo_skills``/``include_posthog``, the ``bool | None``
    skill flags use ``None`` to mean "read the settings default", not "disabled" —
    pass ``False`` explicitly to force a skill off regardless of settings.
    """
    if include_multi_repo_skills is None:
        include_multi_repo_skills = settings.SPEC_AGENT_INCLUDE_MULTI_REPO_SKILLS
    if include_grilling_skill is None:
        include_grilling_skill = (
            settings.SPEC_AGENT_INCLUDE_GRILLING_SKILL and not is_ci_mode()
        )
    if include_service_repo_registry is None:
        include_service_repo_registry = include_multi_repo_skills
    if include_posthog is None:
        include_posthog = settings.SPEC_AGENT_INCLUDE_POSTHOG
    if include_figma is None:
        include_figma = settings.SPEC_AGENT_INCLUDE_FIGMA

    shared_names: list[str] = []
    if include_openspec_skills:
        shared_names.extend(settings.OPENSPEC_LIFECYCLE_SKILL_NAMES)
    if include_openspec_commands_skill:
        shared_names.append(settings.OPENSPEC_COMMANDS_SKILL_NAME)
    if include_org_skills:
        shared_names.extend(settings.SPEC_AGENT_ORG_SKILL_NAMES)
    shared_names.extend(settings.SPEC_DIRECTORY_SKILL_NAMES)
    if include_service_dependency_guide:
        shared_names.append("service-dependency-guide")

    seen: set[str] = set()
    ordered_shared: list[str] = []
    for name in shared_names:
        if name not in seen:
            seen.add(name)
            ordered_shared.append(name)

    skill_sources: list[tuple[Path, list[str]]] = []
    if ordered_shared:
        skill_sources.append((_SHARED_SKILLS_DIR, ordered_shared))
    if include_multi_repo_skills:
        skill_sources.append((_SPEC_AGENT_SKILLS_DIR, list(_MULTI_REPO_SKILL_NAMES)))
    if include_grilling_skill:
        skill_sources.append((_SPEC_AGENT_SKILLS_DIR, list(_GRILLING_SKILL_NAMES)))
    if include_email_otp:
        skill_sources.append((_DISCOVERY_SKILLS_DIR, list(_EMAIL_OTP_SKILL_NAMES)))
    if include_web_discovery_skill:
        skill_sources.append((_DISCOVERY_SKILLS_DIR, list(_WEB_DISCOVERY_SKILL_NAMES)))

    bundles: list = []
    if skill_sources:
        from src.agents.org_skills_sync import register_skill_toolset  # noqa: PLC0415

        toolset = build_combined_skill_toolset(*skill_sources)
        register_skill_toolset(toolset, *skill_sources)
        bundles.append([toolset])

    openspec_and_domain: list = []
    if include_openspec_tools:
        openspec_and_domain.extend(
            [
                openspec_init_project,
                openspec_list_changes,
                openspec_create_change,
                openspec_get_status,
                openspec_get_instructions,
                openspec_get_apply_instructions,
                openspec_validate_item,
                offload_sync_tool(openspec_write_artifacts),
            ]
        )
    if include_design_system_tool:
        openspec_and_domain.extend(
            [fetch_design_system_guide, list_design_system_components]
        )
    if include_home_openapi_tool:
        # Cache miss / JSON parse of the ~1.6MB spec is sync I/O+CPU — offload
        # so a live GitHub fetch cannot hold the conductor-server event loop.
        openspec_and_domain.append(offload_sync_tool(fetch_home_core_openapi))
    if include_xano_kb_tools:
        openspec_and_domain.extend(offload_sync_tool(tool) for tool in XANO_KB_TOOLS)
    if include_business_context_tool:
        openspec_and_domain.append(fetch_business_context)
    if include_website_asset_tools:
        # Sync + blocking network/file I/O — offloaded so a stylesheet-following
        # discovery pass or a page's worth of downloads does not hold the
        # conductor-server event loop.
        openspec_and_domain.extend(
            offload_sync_tool(tool)
            for tool in (
                discover_website_assets,
                download_website_assets,
                rewrite_asset_references,
            )
        )
    if include_visual_diff_tools:
        # Lets the Planner check a captured reference against itself (e.g. two
        # breakpoints) while authoring a visual-match requirement, using the same
        # scoring the Coder's Verifier will apply.
        openspec_and_domain.extend(
            offload_sync_tool(tool)
            for tool in (compare_screenshots, compare_computed_styles)
        )
        openspec_and_domain.extend(
            offload_sync_tool(tool)
            for tool in (export_figma_baseline, validate_visual_acceptance_contract)
        )
    if openspec_and_domain:
        bundles.append(openspec_and_domain)

    if include_service_dependency_graph:
        bundles.append(
            [
                service_dependency_stats,
                service_dependency_find,
                service_dependency_get_dependencies,
                service_dependency_get_dependents,
            ]
        )

    if include_service_repo_registry:
        bundles.append(
            [
                service_repo_registry_lookup,
                service_repo_registry_upsert,
            ]
        )

    if include_browser_tool:
        bundles.append([create_browser_tool()])
    if include_api_discovery_tools and include_browser_tool:
        bundles.append(api_discovery_bundle())

    if include_email_otp:
        bundles.append([get_inbox_tool])

    if include_credential_memory:
        bundles.append(
            [
                save_credential,
                update_credential,
                delete_credential,
                save_procedure,
                update_procedure,
                delete_procedure,
                search_procedures,
            ]
        )

    if include_posthog:
        bundles += _build_posthog_bundles()

    if include_figma:
        from src.tools.figma_tools import build_figma_tools  # noqa: PLC0415

        figma_filter = _parse_tools_csv(settings.FIGMA_TOOLS)
        figma_tools = build_figma_tools(tool_filter=figma_filter)
        if figma_tools:
            bundles.append(figma_tools)

    if include_github_project_tools:
        # gh CLI-backed PR status (gh_pr_status/gh_pr_view/gh_pr_list) and
        # project-board tools — lets the Planner check whether a delivered PR
        # merged before planning follow-up work.
        bundles.append(github_project_bundle())

    bundles.extend(
        [
            github_write_bundle(
                create_pull_request=create_pull_request,
                extras=[search_repositories],
            ),
            github_issue_bundle(
                fetch_github_issue=claiming_fetch_github_issue("issue_to_spec"),
                extras=[record_pr_link_on_issue],
            ),
            filesystem_write_bundle(),
            agent_utilities_bundle(include_slack_surface=include_slack_surface),
        ]
    )

    agent_tools = combine_tool_bundles(*bundles)
    try:
        tool_names = [
            getattr(tool, "name", None)
            or getattr(tool, "__name__", None)
            or tool.__class__.__name__
            for tool in agent_tools
        ]
        logger.info("registering_tools", len=len(tool_names), tool_names=tool_names)
    except Exception as e:  # noqa: BLE001
        logger.warning("could_not_log_tool_names", error=e)
    return agent_tools
