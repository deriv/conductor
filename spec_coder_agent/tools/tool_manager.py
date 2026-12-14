"""Tool manager for the spec-based coder agent."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import src.tools.github_write_allowed_paths as github_tools
from discovery_agent.tools.credential_memory import (
    delete_credential,
    delete_procedure,
    save_credential,
    save_procedure,
    search_procedures,
    update_credential,
    update_procedure,
)
from spec_agent.tools.business_context_tool import fetch_business_context
from spec_agent.tools.design_system_tool import fetch_design_system_guide
from spec_agent.tools.openspec_tools import (
    openspec_get_apply_instructions,
    openspec_get_instructions,
    openspec_get_status,
    openspec_init_project,
    openspec_list_changes,
    openspec_validate_item,
)
from src.browser.browser_tool import create_browser_tool
from src.config.settings import settings
from src.email import get_inbox_tool
from src.logging import get_logger
from src.tools.async_offload import offload_sync_tool
from src.tools.background_process import (
    background_process_status,
    start_background_process,
    stop_background_process,
)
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
from src.tools.command_line_allowed_paths import create_run_command_with_pr_redirect
from src.tools.home_openapi_tool import fetch_home_core_openapi
from src.tools.record_pr_link_on_issue import (
    claiming_fetch_github_issue,
    record_pr_link_on_issue,
)
from src.tools.visual_acceptance_tools import (
    validate_visual_acceptance_contract,
    validate_visual_acceptance_evidence,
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
from system_analysis_agent.tools.service_dependency_tools import (
    service_dependency_find,
    service_dependency_get_dependencies,
    service_dependency_get_dependents,
    service_dependency_stats,
)

from .design_system_components_tool import list_design_system_components
from .service_api_contract_tool import fetch_service_api_contract

logger = get_logger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SHARED_SKILLS_DIR = _REPO_ROOT / "src" / "agents" / "skills"
_DISCOVERY_SKILLS_DIR = _REPO_ROOT / "discovery_agent" / "skills"
_EMAIL_OTP_SKILL_NAMES = ["email-otp"]
_WEB_DISCOVERY_SKILL_NAMES = ["web-discovery"]

# Sync factory result — registered via offload_sync_tool so long-running
# commands (e.g. npm run test:e2e:full) run on a worker thread instead of
# blocking the conductor-server event loop and starving other sessions'
# ensure_session/health requests. See src/tools/async_offload.py.
_run_command_sync = create_run_command_with_pr_redirect(
    github_tools.create_pull_request,
    github_tools.update_pull_request_description,
)
run_command = offload_sync_tool(_run_command_sync)


def _parse_tools_csv(raw: str) -> list[str] | None:
    names = [part.strip() for part in raw.split(",") if part.strip()]
    return names or None


def _build_posthog_bundles() -> list:
    from src.tools.posthog_mcp import build_posthog_mcp_toolset  # noqa: PLC0415

    tool_filter = _parse_tools_csv(settings.POSTHOG_MCP_V2_TOOLS)
    if tool_filter is None:
        return []
    toolset = build_posthog_mcp_toolset(tool_filter=tool_filter, version=2)
    if toolset is None:
        return []
    return [[toolset]]


def _build_figma_bundles() -> list:
    from src.tools.figma_tools import build_figma_tools  # noqa: PLC0415

    tool_filter = _parse_tools_csv(settings.FIGMA_TOOLS)
    tools = build_figma_tools(tool_filter=tool_filter)
    if not tools:
        return []
    return [tools]


def get_agent_tools(  # noqa: PLR0913
    *,
    include_org_skills: bool = True,
    include_openspec_skills: bool = True,
    include_openspec_commands_skill: bool = True,
    include_spec_based_coder_skill: bool = True,
    include_website_builder_skill: bool = True,
    include_website_cloning_skill: bool = True,
    include_service_dependency_guide: bool = True,
    include_playwright_skills: bool = True,
    include_openspec_tools: bool = True,
    include_design_system_tools: bool = True,
    include_home_openapi_tool: bool = True,
    include_xano_kb_tools: bool = True,
    include_service_api_contract_tool: bool = True,
    include_business_context_tool: bool = True,
    include_website_asset_tools: bool = True,
    include_visual_diff_tools: bool = True,
    include_service_dependency_graph: bool = True,
    include_browser_tool: bool = True,
    include_api_discovery_tools: bool = True,
    include_dev_server_tools: bool = True,
    include_playwright_runners: bool = True,
    include_email_otp: bool = True,
    include_web_discovery_skill: bool = True,
    include_credential_memory: bool = True,
    include_posthog: bool | None = None,
    include_figma: bool | None = None,
    include_run_command: bool = True,
    include_github_project_tools: bool = True,
    include_slack_surface: bool = True,
    additional_skill_sources: Sequence[tuple[Path, list[str]]] = (),
) -> list:
    """Compose spec-based coder tools via include_* flags (settings-driven names).

    Unattended Spec-to-PR clones pass CI defaults from
    ``src.utils.spec_ci_unattended.SPEC_CODER_CI_TOOL_KWARGS``. Slack uses
    these function defaults.
    """
    if include_posthog is None:
        include_posthog = settings.SPEC_CODER_INCLUDE_POSTHOG
    if include_figma is None:
        include_figma = settings.SPEC_CODER_INCLUDE_FIGMA

    skill_sources: list[tuple[Path, list[str]]] = []
    shared_names: list[str] = []
    if include_openspec_skills:
        shared_names.extend(settings.OPENSPEC_LIFECYCLE_SKILL_NAMES)
    if include_openspec_commands_skill:
        shared_names.append(settings.OPENSPEC_COMMANDS_SKILL_NAME)
    if include_org_skills:
        shared_names.extend(settings.SPEC_CODER_ORG_SKILL_NAMES)
    shared_names.extend(settings.SPEC_CODER_SPEC_DIRECTORY_SKILL_NAMES)
    domain: list[str] = []
    if include_spec_based_coder_skill:
        domain.append("spec-based-coder")
    if include_website_builder_skill:
        domain.append("website-builder")
    if include_website_cloning_skill:
        domain.append("website-cloning")
    if (
        include_spec_based_coder_skill
        and include_website_builder_skill
        and include_website_cloning_skill
    ):
        domain = list(settings.SPEC_CODER_AGENT_SKILL_NAMES)
    shared_names.extend(domain)
    if include_service_dependency_guide:
        shared_names.extend(settings.SPEC_CODER_SHARED_SKILL_NAMES)

    # de-dupe preserving order
    seen: set[str] = set()
    ordered_shared: list[str] = []
    for name in shared_names:
        if name not in seen:
            seen.add(name)
            ordered_shared.append(name)
    if ordered_shared:
        skill_sources.append((_SHARED_SKILLS_DIR, ordered_shared))

    if include_playwright_skills:
        skill_sources.append(
            (
                _DISCOVERY_SKILLS_DIR,
                list(settings.SPEC_CODER_PLAYWRIGHT_SKILL_NAMES),
            )
        )
    if include_email_otp:
        skill_sources.append((_DISCOVERY_SKILLS_DIR, list(_EMAIL_OTP_SKILL_NAMES)))
    if include_web_discovery_skill:
        skill_sources.append((_DISCOVERY_SKILLS_DIR, list(_WEB_DISCOVERY_SKILL_NAMES)))
    skill_sources.extend(additional_skill_sources)

    bundles: list = []
    if skill_sources:
        from src.agents.org_skills_sync import register_skill_toolset  # noqa: PLC0415

        toolset = build_combined_skill_toolset(*skill_sources)
        register_skill_toolset(toolset, *skill_sources)
        bundles.append([toolset])

    openspec_and_domain: list = []
    if include_openspec_tools:
        # No `openspec_create_change`: this agent is Executor + Verifier only
        # (Apply -> Verify -> Sync -> Archive). Creating/overwriting a change's
        # spec is the Planner's (spec_agent) job — giving this tool to the
        # spec-based coder risks it recreating (and thereby wiping) a spec that
        # spec_agent already authored instead of applying/syncing it.
        openspec_and_domain.extend(
            [
                openspec_init_project,
                openspec_list_changes,
                openspec_get_status,
                openspec_get_instructions,
                openspec_get_apply_instructions,
                openspec_validate_item,
            ]
        )
    if include_design_system_tools:
        openspec_and_domain.extend(
            [fetch_design_system_guide, list_design_system_components]
        )
    if include_home_openapi_tool:
        # Cache miss / JSON parse of the ~1.6MB spec is sync I/O+CPU — offload
        # so a live GitHub fetch cannot hold the conductor-server event loop.
        openspec_and_domain.append(offload_sync_tool(fetch_home_core_openapi))
    if include_xano_kb_tools:
        openspec_and_domain.extend(offload_sync_tool(tool) for tool in XANO_KB_TOOLS)
    if include_service_api_contract_tool:
        openspec_and_domain.append(fetch_service_api_contract)
    if include_business_context_tool:
        openspec_and_domain.append(fetch_business_context)
    if include_website_asset_tools:
        # All three are sync and do blocking network/file I/O — a page's worth of
        # assets, or a stylesheet-following discovery pass, would otherwise hold
        # the conductor-server event loop and starve other sessions (same reason
        # run_command is offloaded above).
        openspec_and_domain.extend(
            offload_sync_tool(tool)
            for tool in (
                discover_website_assets,
                download_website_assets,
                rewrite_asset_references,
            )
        )
    if include_visual_diff_tools:
        # Reference-site counterpart to the figma_diff_* tools: scores the built
        # page against a capture instead of a Figma frame. Pillow/numpy work on a
        # full-page screenshot is CPU-bound, so offload these too.
        openspec_and_domain.extend(
            offload_sync_tool(tool)
            for tool in (compare_screenshots, compare_computed_styles)
        )
        openspec_and_domain.extend(
            offload_sync_tool(tool)
            for tool in (
                validate_visual_acceptance_contract,
                validate_visual_acceptance_evidence,
            )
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

    if include_dev_server_tools:
        bundles.append(
            [
                start_background_process,
                background_process_status,
                stop_background_process,
            ]
        )

    if include_browser_tool:
        # Same shared browser server other agents use (openclaw-browser). The
        # code-executor Service is headless, so this server reaches a
        # start_background_process dev server directly at
        # http://code-executor:<port> — no separate browser server needed.
        bundles.append(
            [
                create_browser_tool(
                    sandbox_bridge_url=settings.BROWSER_SERVER_URL,
                    allow_host_control=False,
                )
            ]
        )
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

    if include_playwright_runners:
        try:
            from discovery_agent.tools.playwright import (  # noqa: PLC0415
                load_playwright_best_practices,
                run_playwright_script,
                test_debug,
                test_run,
            )

            bundles.append(
                [
                    load_playwright_best_practices,
                    run_playwright_script,
                    test_run,
                    test_debug,
                ]
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("playwright_runners_unavailable", error=str(exc))

    if include_posthog:
        bundles += _build_posthog_bundles()
    if include_figma:
        bundles += _build_figma_bundles()

    if include_github_project_tools:
        # gh CLI-backed PR status (gh_pr_status/gh_pr_view/gh_pr_list) and
        # project-board tools — lets the Coder verify whether its delivered PR
        # merged without leaving the session.
        bundles.append(github_project_bundle())

    extras: list = []
    if include_run_command:
        extras.append(run_command)

    bundles.extend(
        [
            github_write_bundle(),
            github_issue_bundle(
                fetch_github_issue=claiming_fetch_github_issue("spec_to_pr"),
                extras=[record_pr_link_on_issue],
            ),
            filesystem_write_bundle(),
            extras,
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
