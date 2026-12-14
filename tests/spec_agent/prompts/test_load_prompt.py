"""Prompt regression tests for the OpenSpec Planner (spec_agent)."""

from pathlib import Path

from spec_agent.prompts.load_prompt import load_spec_agent_prompt

PROMPT_PATH = Path("spec_agent/prompts/agent_prompt.yaml")


def test_spec_agent_prompt_loads() -> None:
    prompt = load_spec_agent_prompt(PROMPT_PATH)
    assert prompt.agent_name == "spec_agent"
    assert "Planner" in prompt.agent_description
    assert "OpenSpec CLI state is the source of truth" in prompt.agent_instruction


def test_spec_agent_prompt_has_ci_mode_placeholder() -> None:
    instruction = load_spec_agent_prompt(PROMPT_PATH).agent_instruction
    assert "{issue_to_spec_ci_mode_operating_rules}" in instruction


def test_spec_agent_prompt_is_planner_only() -> None:
    instruction = load_spec_agent_prompt(PROMPT_PATH).agent_instruction
    assert "Planner" in instruction
    assert "product/website code" in instruction
    assert "Explore → Propose → Update" in instruction
    assert "tasks.md" in instruction
    assert "feature PR" in instruction
    assert "must never reach the default branch" in instruction
    assert "same branch" in instruction
    assert "openspec_create_change" in instruction
    assert "openspec-store-guide" not in instruction
    assert "OPENSPEC_STORE" not in instruction


def test_spec_agent_prompt_does_not_own_product_apply_sync_archive() -> None:
    instruction = load_spec_agent_prompt(PROMPT_PATH).agent_instruction
    assert "Delivery Flow" not in instruction
    assert "## 7. Apply Flow" not in instruction
    assert "openspec-deliver-multi-repo" not in instruction


def test_spec_agent_prompt_grounds_website_specs_in_posthog() -> None:
    instruction = load_spec_agent_prompt(PROMPT_PATH).agent_instruction
    assert "posthog_read-data-schema" in instruction
    assert "posthog_query-funnel" in instruction
    assert "signup → verification →" in instruction
    assert "never invent analytics" in instruction
    assert "Treat PostHog as read-only" in instruction


def test_spec_agent_prompt_injects_runtime_placeholders() -> None:
    instruction = load_spec_agent_prompt(PROMPT_PATH).agent_instruction
    formatted = instruction.format(
        github_org="your-org",
        github_username="spec-agent-bot",
        go_service_template_repo="your-org/service-template",
        spec_to_pr_org_workflow_doc_url=(
            "https://github.com/your-org/conductor/blob/qa/"
            "docs/core_automation/spec-to-pr-org-workflow.md"
        ),
        issue_to_spec_shared_workflow_doc_url=(
            "https://github.com/your-org/conductor/blob/qa/"
            "docs/core_automation/issue-to-spec-shared-workflow.md"
        ),
        issue_to_spec_ci_mode_operating_rules="",
    )
    assert "your-org/service-template" in formatted
    assert "{go_service_template_repo}" not in formatted
    assert "{github_org}" not in formatted
    assert "spec-to-pr-org-workflow.md" in formatted
    assert "{spec_to_pr_org_workflow_doc_url}" not in formatted
    assert "issue-to-spec-shared-workflow.md" in formatted
    assert "{issue_to_spec_shared_workflow_doc_url}" not in formatted
    assert "{issue_to_spec_ci_mode_operating_rules}" not in formatted


def test_spec_agent_prompt_documents_spec_to_pr_shared_workflow() -> None:
    instruction = load_spec_agent_prompt(PROMPT_PATH).agent_instruction
    assert "Spec-to-PR shared workflow" in instruction
    assert "spec_coder_agent" in instruction
    assert "{spec_to_pr_org_workflow_doc_url}" in instruction


def test_spec_agent_prompt_documents_issue_to_spec_shared_workflow() -> None:
    instruction = load_spec_agent_prompt(PROMPT_PATH).agent_instruction
    assert "Issue-to-Spec shared workflow" in instruction
    assert "create-spec" in instruction
    assert "`builder`" in instruction
    assert "{issue_to_spec_shared_workflow_doc_url}" in instruction
    assert "does not suggest `conductor-fix`" in instruction
    assert "Issue-to-PR is not a shortcut" in instruction


def test_spec_agent_prompt_forbids_per_task_issue_fanout() -> None:
    """tasks.md is the Executor's work list; child issues only clutter the tracker."""
    instruction = load_spec_agent_prompt(PROMPT_PATH).agent_instruction
    flat = " ".join(instruction.split())
    assert "never split it into GitHub issues" in flat
    assert "Never create one GitHub issue per `tasks.md` task" in flat
    assert "the *only* issue you may create in a run" in flat
    assert "Fan `tasks.md` into GitHub issues" not in flat
    assert "fan out to GitHub issues" not in flat
    assert "tasks→issues" not in flat


def test_spec_agent_prompt_routes_org_v1_skills() -> None:
    instruction = load_spec_agent_prompt(PROMPT_PATH).agent_instruction
    assert "spec-standard" in instruction
    assert "code-to-spec" in instruction
    assert "convert-spec" in instruction
    assert "your-org/v1" in instruction
    assert "your-org/spec-directory" in instruction
    assert "Requirements: <heading>" in instruction


def test_spec_agent_prompt_records_spec_pr_on_originating_issue() -> None:
    instruction = load_spec_agent_prompt(PROMPT_PATH).agent_instruction
    flat = " ".join(instruction.split())
    assert "record_pr_link_on_issue" in flat
    assert "Never invent or default a repository" in flat
    assert "create_github_issue" in flat
    assert "A Slack recap of the URL is not a substitute" in flat
    assert (
        "Skip `record_pr_link_on_issue` when GitHub Actions CI mode is ACTIVE" in flat
    )
    assert "Relates to #<issue>" in flat
    assert "never `Closes`/`Fixes`/`Resolves`" in flat
    assert "never `gh_pr_link_issue`" in flat
