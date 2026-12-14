"""Unattended Issue-to-Spec / Spec-to-PR profile (single place to edit).

How to change this
------------------
* Drop or keep a **tool** on CI jobs: edit ``_SPEC_CI_TOOL_KWARGS_SHARED``
  (both agents) or ``SPEC_AGENT_CI_TOOL_KWARGS`` / ``SPEC_CODER_CI_TOOL_KWARGS``.
* Drop a **prompt/factory block** (canvas, mermaid, Slack thread, …): edit
  ``SPEC_CI_FACTORY_KWARGS``. Interactive extras stay in each agent's
  ``build_agent``; ``spec_factory_kwargs`` overlays this dict for CI.
* Change **job prompt** skip rules: edit ``ISSUE_TO_SPEC_CI_SKIP_PROMPT`` /
  ``SPEC_TO_PR_CI_SKIP_PROMPT`` (GHA runners interpolate them).
* Register another CI-lean clone: add a row to ``CI_LEAN_AGENT_BUILDERS``.

Why a second agent instance
---------------------------
Those jobs run on conductor-server's ci_browser_jobs poller, which shares the
process with interactive Slack. ``ISSUE_TO_PR_CI_MODE`` is set on the GitHub
Actions runner, not on that long-lived process, so ``is_ci_mode()`` cannot
slim Slack ``root_agent``.

Keeps browser / Figma / Playwright / credentials — UI builder jobs still need
them. Drops Slack-only surface, PostHog, GitHub Project boards, grilling, and
the HTML canvas (a nested designer model call).

``modify_pr_agent`` is also registered here for Modify PR coding
runs (full OpenSpec journey on an existing PR).
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping
from typing import Any

from src.logging import get_logger
from src.utils.lazy_agent_registry import LazyAgentRegistry

logger = get_logger(__name__)

# (force_agent id, module, builder attr). Poller keys must match GHA force_agent.
CI_LEAN_AGENT_BUILDERS: tuple[tuple[str, str, str], ...] = (
    (
        "discovery_agent_explore",
        "discovery_agent.agent",
        "build_ci_explore_agent",
    ),
    (
        "discovery_agent_verify",
        "discovery_agent.agent",
        "build_ci_verify_agent",
    ),
    ("spec_agent", "spec_agent.agent", "build_agent"),
    ("spec_coder_agent", "spec_coder_agent.agent", "build_agent"),
    (
        "spec_coder_agent_non_ui",
        "spec_coder_agent.agent",
        "build_non_ui_agent",
    ),
    ("modify_pr_agent", "modify_pr_agent.agent", "build_agent"),
    ("issue_to_pr_agent", "issue_to_pr_agent.agent", "build_agent"),
    ("code_reviewer_agent", "code_reviewer.agent", "build_agent"),
    ("security_reviewer_agent", "security_reviewer.agent", "build_agent"),
)

_SPEC_CI_TOOL_KWARGS_SHARED: dict[str, Any] = {
    "include_posthog": False,
    "include_github_project_tools": False,
    "include_slack_surface": False,
}

SPEC_AGENT_CI_TOOL_KWARGS: dict[str, Any] = {
    **_SPEC_CI_TOOL_KWARGS_SHARED,
    "include_grilling_skill": False,
    # Keep specialized expertise lazily available; only the duplicate inline
    # OpenSpec command block is removed from CI system instructions.
    "include_openspec_commands_skill": True,
    "include_service_dependency_guide": True,
}

SPEC_CODER_CI_TOOL_KWARGS: dict[str, Any] = dict(_SPEC_CI_TOOL_KWARGS_SHARED)

SPEC_CODER_NON_UI_CI_TOOL_KWARGS: dict[str, Any] = {
    **SPEC_CODER_CI_TOOL_KWARGS,
    "include_website_builder_skill": False,
    "include_website_cloning_skill": False,
    "include_playwright_skills": False,
    "include_design_system_tools": False,
    "include_website_asset_tools": False,
    "include_visual_diff_tools": False,
    "include_browser_tool": False,
    "include_api_discovery_tools": False,
    "include_dev_server_tools": False,
    "include_playwright_runners": False,
    "include_email_otp": False,
    "include_web_discovery_skill": False,
    "include_credential_memory": False,
    "include_figma": False,
}

# Same lean drops as Spec Coder; tools still include Propose extras in
# modify_pr_agent.tools.tool_manager (openspec_create_change + repo skills).
MODIFY_PR_CI_TOOL_KWARGS: dict[str, Any] = dict(_SPEC_CI_TOOL_KWARGS_SHARED)

SPEC_CI_FACTORY_KWARGS: dict[str, Any] = {
    "include_html_block": False,
    "include_mermaid_usage_block": False,
    "include_pdf_report_block": False,
    "include_slack_card_block": False,
    "include_slack_thread_block": False,
    "include_posthog_tools_block": False,
    "include_large_file_block": False,
}

ISSUE_TO_SPEC_CI_SKIP_PROMPT = (
    "This run has no Slack thread. Do not publish an HTML canvas, PDF, Slack "
    "card, or mermaid chart. Skip PostHog unless the issue is about analytics "
    "instrumentation. Do not load website-cloning, product-mockup, or "
    "reference-design-capture unless the issue names a UI surface, a Figma "
    "URL, or a site whose look must be matched. Fetch binding business context "
    "before drafting. If it is unavailable, identify the transport/configuration "
    "error and report the missing evidence; never invent business rules or treat "
    "TBDs as approved requirements. Batch independent reads where possible. Keep "
    "a brief evidence/decision checklist with paths, requirements, unresolved "
    "questions, artifacts written, and validation results. Research named gaps; "
    "once evidence is sufficient, use openspec_write_artifacts to write and validate "
    "the related artifacts in one tool call. Review its actual validation results "
    "and repair failures. Targeted rereads and further research remain available."
)

SPEC_TO_PR_CI_SKIP_PROMPT = (
    "This run has no Slack thread — do not publish canvases, PDFs, or Slack "
    "cards, and skip PostHog unless the change is analytics instrumentation. "
    "Skip Playwright, browser_tool verification, and Figma visual gates unless "
    "the change is UI/web or includes `visual-acceptance.yaml`."
)

MODIFY_PR_CI_SKIP_PROMPT = (
    "This run has no Slack thread — do not publish canvases, PDFs, or Slack "
    "cards, and skip PostHog unless the change is analytics instrumentation. "
    "Skip Playwright, browser_tool verification, and Figma visual gates unless "
    "the change is UI/web or includes `visual-acceptance.yaml`. Work only on "
    "the existing PR branch; never open a second PR."
)


def merge_tool_kwargs(
    unattended_ci: bool,
    ci_kwargs: Mapping[str, Any],
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return get_agent_tools kwargs: empty for Slack, *ci_kwargs* for CI jobs."""
    kwargs = dict(ci_kwargs) if unattended_ci else {}
    if overrides:
        kwargs.update(overrides)
    return kwargs


def merge_spec_agent_tool_kwargs(
    unattended_ci: bool, overrides: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Planner get_agent_tools kwargs. Prefer this over copying the CI dict."""
    return merge_tool_kwargs(unattended_ci, SPEC_AGENT_CI_TOOL_KWARGS, overrides)


def merge_spec_coder_tool_kwargs(
    unattended_ci: bool, overrides: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Coder get_agent_tools kwargs. Prefer this over copying the CI dict."""
    return merge_tool_kwargs(unattended_ci, SPEC_CODER_CI_TOOL_KWARGS, overrides)


def merge_modify_pr_tool_kwargs(
    unattended_ci: bool, overrides: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Modify PR get_agent_tools kwargs (Spec Coder lean drops + Propose extras)."""
    return merge_tool_kwargs(unattended_ci, MODIFY_PR_CI_TOOL_KWARGS, overrides)


def spec_factory_kwargs(
    unattended_ci: bool, interactive: Mapping[str, Any]
) -> dict[str, Any]:
    """Interactive factory flags, with ``SPEC_CI_FACTORY_KWARGS`` winning on CI.

    Define Slack extras in the agent. To turn one off for CI, add it to
    ``SPEC_CI_FACTORY_KWARGS`` — do not fork a second interactive dict.
    """
    merged = dict(interactive)
    if unattended_ci:
        merged.update(SPEC_CI_FACTORY_KWARGS)
    return merged


def _make_ci_lean_loader(
    agent_id: str, module_name: str, builder_attr: str
) -> Callable[[], Any]:
    """Return a loader that imports *module_name* and calls its CI builder.

    Kept at module level so tests can continue patching
    ``src.utils.spec_ci_unattended.importlib.import_module``.
    """

    def _load() -> Any:
        try:
            module = importlib.import_module(module_name)
            return getattr(module, builder_attr)(unattended_ci=True)
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "unattended_spec_agent_build_failed",
                agent_id=agent_id,
                error=str(exc),
            )
            raise RuntimeError(f"failed to build unattended agent {agent_id}") from exc

    return _load


def overlay_unattended_spec_agents(registry: dict[str, Any]) -> dict[str, Any]:
    """Replace Slack spec agents with CI-lean clones for the ci_browser poller.

    Issue-to-Spec / Spec-to-PR enqueue ``force_agent=spec_agent`` /
    ``spec_coder_agent``. Using interactive ``root_agent`` would keep the HTML
    canvas, PostHog, Slack research AgentTool, and GitHub Project board on
    every model call of a job that has no Slack thread.

    Builds are deferred (LazyAgentRegistry): the heavy agent modules are
    imported on the first job that requests each agent, not at server
    startup. The fail-loud contract is preserved — a builder failure raises
    RuntimeError on first access, failing that job instead of silently
    keeping the interactive agent.
    """
    out = LazyAgentRegistry(registry)
    for agent_id, module_name, builder_attr in CI_LEAN_AGENT_BUILDERS:
        out.register(
            agent_id,
            _make_ci_lean_loader(agent_id, module_name, builder_attr),
            fail_loud=True,
        )
    return out
