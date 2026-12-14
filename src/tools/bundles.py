"""Shared tool bundle composition helpers."""

import pathlib
from collections.abc import Sequence
from typing import Any

from google.adk.skills import load_skill_from_dir
from google.adk.tools import skill_toolset

import src.tools.file_system_allowed_paths as allowed_path_filesystem_tools
import src.tools.file_system_review_strict as strict_review_filesystem_tools
import src.tools.github_write_allowed_paths as github_write_tools
from src.logging import get_logger
from src.tools.async_offload import offload_sync_tool
from src.tools.clickup import fetch_clickup_task_description
from src.tools.current_date import get_current_date
from src.utils.ci_shell_routing import apply_ci_shell_routing
from src.utils.skill_name import is_safe_skill_name as _is_safe_skill_name

logger = get_logger(__name__)


def _offload_tools(tools: Sequence[Any]) -> list[Any]:
    """Offload sync FunctionTools; leave toolsets/AgentTools unchanged."""
    return [offload_sync_tool(tool) for tool in tools]


def _resolve_tool(
    tool_namespace: Any,
    tool_name: str,
    override: Any | None,
) -> Any:
    """Resolve a tool from an override or a tool namespace."""
    if override is not None:
        return override
    return getattr(tool_namespace, tool_name)


def github_review_bundle(
    *,
    tool_namespace: Any,
    extras: Sequence[Any] = (),
) -> list[Any]:
    """Return the standard GitHub review tool bundle in canonical order."""
    return _offload_tools(
        [
            tool_namespace.get_pull_request_info,
            tool_namespace.get_pull_request_files,
            tool_namespace.get_pull_request_diff,
            tool_namespace.get_pull_request_comments,
            tool_namespace.get_pull_request_reviews,
            tool_namespace.add_pull_request_comment,
            tool_namespace.review_pull_request,
            tool_namespace.checkout_pull_request,
            tool_namespace.clone_repository,
            tool_namespace.cleanup_repository,
            *extras,
        ]
    )


def github_read_bundle(
    *,
    tool_namespace: Any = github_write_tools,
    clone_repository: Any | None = None,
    checkout_commit: Any | None = None,
    switch_branch: Any | None = None,
    extras: Sequence[Any] = (),
) -> list[Any]:
    """Return the standard GitHub read-only workflow in canonical order."""
    return _offload_tools(
        [
            _resolve_tool(tool_namespace, "clone_repository", clone_repository),
            _resolve_tool(tool_namespace, "checkout_commit", checkout_commit),
            _resolve_tool(tool_namespace, "switch_branch", switch_branch),
            *extras,
        ]
    )


def github_write_bundle(
    *,
    tool_namespace: Any = github_write_tools,
    clone_repository: Any | None = None,
    switch_branch: Any | None = None,
    create_branch: Any | None = None,
    push_files: Any | None = None,
    create_pull_request: Any | None = None,
    update_pull_request_description: Any | None = None,
    include_clone: bool = True,
    extras: Sequence[Any] = (),
) -> list[Any]:
    """Return the standard GitHub write-workflow bundle in canonical order.

    No fork step: write agents clone the upstream directly (``origin`` IS the
    upstream), branch, push over HTTPS, and open a same-repo PR.
    """
    bundle: list[Any] = []

    if include_clone:
        bundle.append(
            _resolve_tool(tool_namespace, "clone_repository", clone_repository)
        )

    bundle.append(_resolve_tool(tool_namespace, "switch_branch", switch_branch))
    bundle.append(_resolve_tool(tool_namespace, "create_branch", create_branch))
    bundle.append(_resolve_tool(tool_namespace, "push_files", push_files))
    bundle.append(
        _resolve_tool(tool_namespace, "create_pull_request", create_pull_request)
    )
    bundle.append(
        _resolve_tool(
            tool_namespace,
            "update_pull_request_description",
            update_pull_request_description,
        )
    )
    bundle.extend(extras)
    return _offload_tools(bundle)


def github_issue_bundle(
    *,
    tool_namespace: Any | None = None,
    create_github_issue: Any | None = None,
    fetch_github_issue: Any | None = None,
    extras: Sequence[Any] = (),
) -> list[Any]:
    """Return the standard GitHub issue-lifecycle bundle in canonical order.

    Order is read-then-write, matching the convention in the sibling GitHub
    bundles: list/fetch/list-labels/create-label, then create/assign/comment/close.

    ``tool_namespace`` defaults via a deferred, function-local import of
    ``discovery_agent.tools.github`` (not a module-level default) because the
    issue tools live in an agent package rather than ``src.tools`` — the same
    pattern already used by ``agent_utilities_bundle`` and ``large_file_bundle``
    to keep this module free of import cycles back through an agent.

    ``create_github_issue`` and ``fetch_github_issue`` accept overrides because
    ``bughunt_agent`` wraps create and spec/coder wrap fetch to claim the
    builder conversation. The other tools have no per-agent variants.
    """
    if tool_namespace is None:
        from discovery_agent.tools import github as tool_namespace  # noqa: PLC0415

    return _offload_tools(
        [
            tool_namespace.list_github_issues,
            _resolve_tool(tool_namespace, "fetch_github_issue", fetch_github_issue),
            tool_namespace.list_github_labels,
            tool_namespace.create_github_label,
            _resolve_tool(tool_namespace, "create_github_issue", create_github_issue),
            tool_namespace.assign_github_issue,
            tool_namespace.comment_on_github_issue,
            tool_namespace.close_github_issue,
            *extras,
        ]
    )


def github_project_bundle(*, extras: Sequence[Any] = ()) -> list[Any]:
    """Return the GitHub Project board + PR-status bundle in canonical order.

    Provides the ``GH_PROJECT_TOOLS`` set from ``src.tools.gh_project``: project
    board management (list/view/fields/items) plus pull-request status, view,
    list, create, close, and link-to-issue — all backed by the ``gh`` CLI or
    GitHub App REST. Offloaded so the blocking ``gh`` subprocess calls do not
    hold the conductor-server event loop, matching the convention of the sibling
    GitHub bundles.

    Add this bundle to any agent that needs to check PR merge state or manage
    GitHub Project board items.
    """
    from src.tools.gh_project import GH_PROJECT_TOOLS  # noqa: PLC0415

    return _offload_tools([*GH_PROJECT_TOOLS, *extras])


def filesystem_readonly_bundle(
    *,
    tool_namespace: Any = strict_review_filesystem_tools,
    extras: Sequence[Any] = (),
) -> list[Any]:
    """Return the standard read-only filesystem tool bundle in canonical order."""
    return _offload_tools(
        [
            tool_namespace.read_text_file,
            tool_namespace.search_files,
            tool_namespace.read_media_file,
            tool_namespace.get_file_info,
            tool_namespace.list_directory_with_sizes,
            tool_namespace.directory_tree,
            *extras,
        ]
    )


def filesystem_write_bundle(
    *,
    tool_namespace: Any = allowed_path_filesystem_tools,
    read_text_file: Any | None = None,
    search_files: Any | None = None,
    write_file: Any | None = None,
    edit_file: Any | None = None,
    create_directory: Any | None = None,
    move_file: Any | None = None,
    delete_file: Any | None = None,
    directory_tree: Any | None = None,
    extras: Sequence[Any] = (),
) -> list[Any]:
    """Return the standard write-capable filesystem tool bundle in canonical order."""
    bundle = [
        _resolve_tool(tool_namespace, "read_text_file", read_text_file),
        _resolve_tool(tool_namespace, "search_files", search_files),
        _resolve_tool(tool_namespace, "write_file", write_file),
        _resolve_tool(tool_namespace, "edit_file", edit_file),
        _resolve_tool(tool_namespace, "create_directory", create_directory),
        _resolve_tool(tool_namespace, "move_file", move_file),
        _resolve_tool(tool_namespace, "delete_file", delete_file),
        _resolve_tool(tool_namespace, "directory_tree", directory_tree),
    ]
    bundle.extend(extras)
    return _offload_tools(bundle)


def documentation_bundle(*tools: Any, extras: Sequence[Any] = ()) -> list[Any]:
    """Return the documentation-search bundle in caller-provided order."""
    return _offload_tools([*tools, *extras])


def api_discovery_bundle() -> list[Any]:
    """Return safe API-traffic capture tools for browser-driven web exploration.

    The tools read the existing browser tab's network log, aggregate XHR/fetch
    calls, and redact credentials and values before returning an endpoint
    inventory.  They do not make or replay HTTP requests.
    """
    from src.tools.api_discovery import (  # noqa: PLC0415
        get_crawled_api_endpoints,
        reset_crawled_api_capture,
    )

    return _offload_tools([reset_crawled_api_capture, get_crawled_api_endpoints])


_slack_research_agent_tool_singleton: Any | None = None


def _slack_research_agent_tool() -> Any:
    """Return the read-only Slack research agent wrapped as an ``AgentTool``.

    Built once and cached: the import is deferred so ``bundles`` stays free of
    an import cycle (the research agent builds through the factory, which
    imports this module), and the single cached instance keeps object identity
    stable across every agent that shares this bundle.
    """
    global _slack_research_agent_tool_singleton
    if _slack_research_agent_tool_singleton is None:
        from google.adk.tools.agent_tool import AgentTool  # noqa: PLC0415

        from slack_research_agent.agent import root_agent  # noqa: PLC0415

        _slack_research_agent_tool_singleton = AgentTool(agent=root_agent)
    return _slack_research_agent_tool_singleton


def agent_utilities_bundle(*, include_slack_surface: bool = True) -> list[Any]:
    """Return the shared agent utility tools (ClickUp task lookup + current date + chart + card + PDF generation + Slack thread fetcher + Slack research agent).

    Provides:
    - ``fetch_clickup_task_description``: look up a ClickUp task by ID.
    - ``fetch_slack_thread``: fetch all messages from a Slack thread URL and
      return a formatted markdown conversation.
    - ``get_current_date``: return today's date and time in UTC so the agent
      can reason about deadlines, relative dates, and time-sensitive queries.
    - ``generate_and_send_chart``: post a native Slack chart from structured
      numeric data (seaborn PNG for PDF embedding and scatter).
    - ``generate_and_send_card``: post a native Slack card (title/body + up to
      3 URL or existing-action buttons) after the text reply.
    - ``generate_pdf_report``: convert a markdown report (with optional inline charts)
      to a styled PDF and upload it directly to the current Slack thread.
    - ``slack_research_agent`` (AgentTool): read-only Slack workspace researcher
      — resolve channel/user names, read channel history, profiles, files, and
      threads. It can only read, never post.

    Add this bundle to any agent that needs task context from ClickUp or whose
    responses may contain numeric findings that benefit from visual representation
    or PDF export.

    ``include_slack_surface=False`` keeps only ``get_current_date`` — unattended
    GitHub Actions turns have no Slack thread to post to, and the nested
    Slack research AgentTool is a large per-call schema cost.
    """
    if not include_slack_surface:
        return _offload_tools([get_current_date])

    from src.tools.card_tool import generate_and_send_card  # noqa: PLC0415
    from src.tools.chart_tool import generate_and_send_chart  # noqa: PLC0415
    from src.tools.pdf_report_tool import generate_pdf_report  # noqa: PLC0415
    from src.tools.slack_thread_tool import fetch_slack_thread  # noqa: PLC0415

    return _offload_tools(
        [
            fetch_clickup_task_description,
            fetch_slack_thread,
            get_current_date,
            generate_and_send_chart,
            generate_and_send_card,
            generate_pdf_report,
            _slack_research_agent_tool(),
        ]
    )


def _skill_placeholder_values() -> dict[str, str]:
    """Settings keys that appear as ``{KEY}`` placeholders inside skill bodies."""
    from src.config.settings import (
        settings,  # local import: avoid cycles at module load
    )

    return {
        "{GITHUB_USERNAME}": settings.GITHUB_USERNAME,
        "{QUALITY_AUTOMATION_REPO}": settings.QUALITY_AUTOMATION_REPO,
        "{MOBILE_APP_REPO}": settings.MOBILE_APP_REPO,
        "{MOBILE_TOOL_ANDROID_APP}": settings.MOBILE_TOOL_ANDROID_APP,
        "{MOBILE_TOOL_IOS_APP}": settings.MOBILE_TOOL_IOS_APP,
        "{SECONDARY_APP_REPO}": settings.SECONDARY_APP_REPO,
        "{MOBILE_TOOL_SECONDARY_ANDROID_APP}": settings.MOBILE_TOOL_SECONDARY_ANDROID_APP,
        "{MOBILE_TOOL_SECONDARY_IOS_APP}": settings.MOBILE_TOOL_SECONDARY_IOS_APP,
        "{MOBILE_TOOL_SECONDARY_UPLOAD_VALID}": settings.MOBILE_TOOL_SECONDARY_UPLOAD_VALID,
        "{MOBILE_TOOL_SECONDARY_UPLOAD_INVALID}": settings.MOBILE_TOOL_SECONDARY_UPLOAD_INVALID,
        "{DISCOVERY_STAGING_BASE_URL}": settings.DISCOVERY_STAGING_BASE_URL
        or "(not set)",
        "{DISCOVERY_PRODUCTION_BASE_URL}": settings.DISCOVERY_PRODUCTION_BASE_URL
        or "(not set)",
        "{DISCOVERY_AUTO_FIX_HUB_REPO}": settings.DISCOVERY_AUTO_FIX_HUB_REPO,
        "{DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS}": (
            settings.DISCOVERY_GITHUB_ACTIONS_ALLOWED_REPOS
            or "(none — Actions tools blocked)"
        ),
        "{DISCOVERY_AUTO_FIX_ENABLED}": (
            "true" if settings.DISCOVERY_AUTO_FIX_ENABLED else "false"
        ),
        "{DISCOVERY_AUTO_FIX_ALLOWED_REPOS}": (
            settings.DISCOVERY_AUTO_FIX_ALLOWED_REPOS or "(any repo)"
        ),
        "{DISCOVERY_BUG_REPORT_REPO}": settings.DISCOVERY_BUG_REPORT_REPO,
        "{DISCOVERY_APP_FIX_REPO}": settings.DISCOVERY_APP_FIX_REPO,
        "{BUGHUNT_SLACK_USERGROUP_ID}": settings.BUGHUNT_SLACK_USERGROUP_ID,
        "{SPEC_DIRECTORY_REPO}": settings.SPEC_DIRECTORY_REPO,
    }


def _substitute_skill_placeholders(text: str) -> str:
    """Replace known ``{SETTING}`` tokens via str.replace (never str.format)."""
    if "{" not in text:
        return text
    updated = text
    for placeholder, value in _skill_placeholder_values().items():
        if placeholder in updated:
            updated = updated.replace(placeholder, str(value))
    return updated


def _substitute_string_map(items: dict[str, Any] | None) -> tuple[dict[str, Any], bool]:
    """Return (updated_map, changed) for a dict of string/bytes values."""
    if not items:
        return {}, False
    updated: dict[str, Any] = {}
    changed = False
    for name, content in items.items():
        if isinstance(content, str):
            substituted = _substitute_skill_placeholders(content)
            updated[name] = substituted
            if substituted != content:
                changed = True
        else:
            updated[name] = content
    return updated, changed


def _apply_skill_placeholders(skill: Any) -> Any:
    """Replace ``{SETTING}`` tokens in all skill string surfaces.

    Covers frontmatter description, instructions, references, assets, and
    script sources. Uses ``str.replace`` only — never ``str.format``.
    """
    updates: dict[str, Any] = {}

    frontmatter = getattr(skill, "frontmatter", None)
    if frontmatter is not None:
        fm_updates: dict[str, Any] = {}
        for field_name in ("description", "compatibility", "license", "allowed_tools"):
            value = getattr(frontmatter, field_name, None)
            if isinstance(value, str):
                substituted = _substitute_skill_placeholders(value)
                if substituted != value:
                    fm_updates[field_name] = substituted
        if fm_updates:
            updates["frontmatter"] = frontmatter.model_copy(update=fm_updates)

    instructions = getattr(skill, "instructions", None)
    if isinstance(instructions, str):
        updated_instructions = _substitute_skill_placeholders(instructions)
        if updated_instructions != instructions:
            updates["instructions"] = updated_instructions

    resources = getattr(skill, "resources", None)
    if resources is not None:
        resource_updates: dict[str, Any] = {}

        updated_refs, refs_changed = _substitute_string_map(
            getattr(resources, "references", None)
        )
        if refs_changed:
            resource_updates["references"] = updated_refs

        updated_assets, assets_changed = _substitute_string_map(
            getattr(resources, "assets", None)
        )
        if assets_changed:
            resource_updates["assets"] = updated_assets

        scripts = getattr(resources, "scripts", None) or {}
        if scripts:
            updated_scripts: dict[str, Any] = {}
            scripts_changed = False
            for name, script in scripts.items():
                src = getattr(script, "src", None)
                if isinstance(src, str):
                    substituted = _substitute_skill_placeholders(src)
                    if substituted != src:
                        updated_scripts[name] = script.model_copy(
                            update={"src": substituted}
                        )
                        scripts_changed = True
                    else:
                        updated_scripts[name] = script
                else:
                    updated_scripts[name] = script
            if scripts_changed:
                resource_updates["scripts"] = updated_scripts

        if resource_updates:
            updates["resources"] = resources.model_copy(update=resource_updates)

    if not updates:
        return skill
    return skill.model_copy(update=updates)


def build_skill_toolset(
    skills_dir: pathlib.Path,
    skill_names: list[str],
) -> skill_toolset.SkillToolset:
    """Load skills from ``skills_dir/<name>/`` for each name in ``skill_names``.

    Args:
        skills_dir:  Base directory that contains one subdirectory per skill.
        skill_names: Ordered list of skill subdirectory names to load.

    Returns:
        A :class:`SkillToolset` containing all successfully loaded skills.

    """
    skills = []
    for name in skill_names:
        if not _is_safe_skill_name(name):
            logger.warning("skill_load_skipped_invalid_name", skill=name)
            continue
        skill_dir = skills_dir / name
        try:
            skills.append(_apply_skill_placeholders(load_skill_from_dir(skill_dir)))
        except Exception as e:  # noqa: BLE001
            logger.warning(
                "skill_load_failed", skill=name, path=str(skill_dir), error=str(e)
            )
    return skill_toolset.SkillToolset(skills=skills)


def build_combined_skill_toolset(
    *sources: tuple[pathlib.Path, list[str]],
) -> skill_toolset.SkillToolset:
    """Load skills from multiple directories into a **single** SkillToolset.

    Each ``SkillToolset`` automatically includes a built-in ``list_skills``
    tool.  Models that reject duplicate tool names (e.g. AWS Bedrock) will
    error when two separate ``SkillToolset`` instances are registered on the
    same agent.  Use this helper to merge skills from different directories so
    that ``list_skills`` only appears once in the final tool list.

    Args:
        *sources: One or more ``(skills_dir, skill_names)`` tuples.  For each
                  tuple every name in ``skill_names`` is loaded from
                  ``skills_dir/<name>/``.

    Returns:
        A single :class:`SkillToolset` containing all successfully loaded
        skills across every source.

    """
    skills = []
    for skills_dir, skill_names in sources:
        for name in skill_names:
            if not _is_safe_skill_name(name):
                logger.warning("skill_load_skipped_invalid_name", skill=name)
                continue
            skill_dir = skills_dir / name
            try:
                skills.append(_apply_skill_placeholders(load_skill_from_dir(skill_dir)))
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "skill_load_failed", skill=name, path=str(skill_dir), error=str(e)
                )
    return skill_toolset.SkillToolset(skills=skills)


def large_file_bundle(*, extras: Sequence[Any] = ()) -> list[Any]:
    """Return the bundle for processing large files staged in Supabase Storage.

    Provides:
    - ``read_staged_file``: read any Supabase-staged file (CSV or plain text)
      in token-safe batches.  File type is auto-detected from the extension;
      pass ``file_type="csv"`` or ``file_type="text"`` to override.
      Iterate until ``next_start_line`` is ``null``.
    - ``write_file`` / ``edit_file``: mutate text under ``/tmp`` (routed to the
      code-executor session workspace in prod) so large Slack uploads can use
      ``post_file_to_slack(file_path=...)`` instead of inlining ``content=``.
    - ``post_file_to_slack``: upload a result file to the current Slack thread.
      Small text/CSV may use ``content=``; larger payloads must use
      ``file_path`` (write with ``write_file`` first).  ``file_path`` reads
      from the code-executor when the path is session-hosted.

    Add this bundle to any agent that needs to process large files uploaded
    by users in Slack or share result files back to Slack.
    """
    from src.tools.csv_slack_tool import post_file_to_slack  # noqa: PLC0415
    from src.tools.file_system_tmp_only import (  # noqa: PLC0415
        edit_file,
        write_file,
    )
    from src.tools.staged_file_reader import read_staged_file  # noqa: PLC0415

    return _offload_tools(
        [read_staged_file, write_file, edit_file, post_file_to_slack, *extras]
    )


def csv_batch_bundle(*, extras: Sequence[Any] = ()) -> list[Any]:
    """Backward-compatible alias for :func:`large_file_bundle`.

    Prefer ``large_file_bundle()`` for new agents.
    """
    return large_file_bundle(extras=extras)


def combine_tool_bundles(*bundles: Sequence[Any]) -> list[Any]:
    """Flatten multiple tool bundles while preserving order.

    Sync FunctionTools are offloaded so ADK does not run them on uvicorn's
    loop (that freeze is what made Slack ``ensure_session`` TCP-connect time
    out while another agent was in a tool call).
    """
    apply_ci_shell_routing()
    combined: list[Any] = []
    for bundle in bundles:
        combined.extend(bundle)
    return _offload_tools(combined)


def supabase_xano_kb_bundle(*, extras: Sequence[Any] = ()) -> list[Any]:
    """Return the Xano knowledge-base tool bundle backed by Supabase.

    Reads from the shared ``xano_files`` Supabase table (created by
    ``supabase/migrations/20260910030805_unify_xano_files.sql``) using the
    project-wide ``CORE_AUTOMATION_SUPABASE_URL`` / ``CORE_AUTOMATION_SUPABASE_API_KEY`` credentials.

    Imports are deferred to avoid circular imports between ``src.tools.bundles``
    and ``src.tools.xano_kb_supabase_tools``.

    Args:
        extras: Optional additional tools to append after the standard set.

    Returns:
        List of five agent-callable tools backed by Supabase.

    """
    from src.tools.xano_kb_supabase_tools import TOOLS  # noqa: PLC0415

    return _offload_tools([*TOOLS, *extras])
