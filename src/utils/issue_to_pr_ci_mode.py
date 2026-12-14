"""GitHub Actions CI mode helpers for unattended issue-to-PR runs."""

from __future__ import annotations

import os
import textwrap


def is_ci_mode() -> bool:
    """Return True when the agent is running from the shared workflow runner."""
    return os.getenv("ISSUE_TO_PR_CI_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def ci_mode_operating_rules() -> str:
    """Prompt block that overrides interactive plan-approval gates in CI."""
    if not is_ci_mode():
        return ""

    return (
        textwrap.dedent("""
        ---
        ## GitHub Actions CI mode (ACTIVE — overrides plan-approval gates)

        `ISSUE_TO_PR_CI_MODE=true`. This run was triggered by the shared `conductor-fix` workflow.
        **Plan approval is PRE-AUTHORIZED.** Do not stop, poll, or wait for user confirmation.

        The issue details in this turn's prompt are authoritative and already fetched by the
        runner — do NOT call `fetch_github_issue` or `trigger_issue_to_pr_ci` yourself; the
        runner also drives the review/fix cycles after your turn (see step 4).

        Required sequence for this run:
        1. Understand the issue and inspect the repository.
        2. State a brief inline plan (2–5 bullets) — then **continue immediately** with tool calls.
        3. Clone the source repository directly; `origin` is the upstream repository. Inspect
           repo skills, branch, implement the minimal fix, run focused validation, push, and
           **create the pull request** referencing `Closes #<issue-number>` (mandatory when a
           fix is needed). Never fork the repository. Every issue — including a one-line fix —
           still goes through the OpenSpec lifecycle from the main prompt: create the change,
           apply it, then sync and archive before pushing.
        4. End the implementation turn once the PR exists. The workflow runner then drives
           the **review-fix loop** (section 10) in follow-up turns: it fetches the PR diff,
           runs automated review, and sends you fix prompts listing CRITICAL/HIGH/MEDIUM
           findings. Apply each fix with `push_files`, then call
           `update_pull_request_description` with the full updated body, and complete every
           fix cycle until the runner reports the PR is clean or the cycle limit is reached.
        5. Do not call `get_pull_request_diff` yourself in CI — the runner fetches the diff.
           Do not end a fix-cycle turn before pushing fixes for the listed findings and
           updating the PR description.

        Git push on hub CI (mandatory):
        - Prefer `push_files` for commit + push. Clone and shell tools run in the
          code-executor under the bound session workspace, not on the GitHub runner.
        - `clone_repository` returns `default_branch: <name>` on the second line — branch
          from that name (or omit `from_branch` in `create_branch` to auto-detect).
        - For `create_pull_request`, omit `base` or pass `""` unless the issue explicitly
          names a target branch; the tool resolves the repository default via GitHub API.
        - **Never** run `git config --unset http.https://github.com/.extraheader` or other
          commands that remove GitHub auth headers — that breaks HTTPS git operations.
        - Do not probe auth (`ssh -T`, `git config`, etc.); use the tools directly.

        Do not treat the plan as your final response. Do not end the implementation turn
        before the PR exists (unless the issue is already resolved or unsafe to implement).

        Suspended for this run only: rules that require waiting for "yes", "approved", or similar
        before implementation or before calling `create_pull_request`.
        ---
    """).strip()
        + "\n\n"
    )


def issue_to_spec_ci_mode_operating_rules() -> str:
    """Prompt block for spec_agent's unattended Issue-to-Spec CI runs (Planner only)."""
    if not is_ci_mode():
        return ""

    return (
        textwrap.dedent("""
        ---
        ## GitHub Actions CI mode (ACTIVE — Issue-to-Spec shared workflow, Planner only)

        `ISSUE_TO_PR_CI_MODE=true`. This run was triggered by the shared Issue-to-Spec
        workflow (the `create-spec` or `builder` label). **Plan approval is PRE-AUTHORIZED.** Do not
        stop, poll, or wait for user confirmation. An automated classifier already
        decided the triggering issue is spec-worthy — do not re-litigate that decision,
        but you may still stop and comment instead of opening a PR if the issue turns
        out to be unsafe, a duplicate, or already specified once you inspect the
        repository.

        No one is present to answer discovery questions in this run — use the issue
        title/body as your discovery input instead of asking. When a requirement is
        ambiguous, make the most reasonable assumption and record it as a TBD/open
        question in the proposal or design doc instead of blocking. (`spec-grilling`
        is already excluded from your toolset for this run via
        `settings.SPEC_AGENT_INCLUDE_GRILLING_SKILL`.)

        Required sequence for this run:
        1. Clone the source repository and inspect repo skills and existing OpenSpec
           changes/specs to avoid duplicating existing work. Create the feature branch
           in that source repository; do not use a fork because Spec-to-PR must push
           implementation and archive commits back to the same branch.
        2. State a brief inline plan (2–5 bullets), then **continue immediately** with
           tool calls — do NOT wait for user approval and do NOT end the turn after
           the plan.
        3. Run the OpenSpec Propose flow: `openspec_init_project` (if needed),
           `openspec_create_change`, then write `proposal.md`, capability delta
           spec(s) under `specs/<capability>/spec.md`, `design.md` (only if needed),
           and `tasks.md`, following the org authoring skills.
        4. Do NOT Apply product code and do NOT fan `tasks.md` out to GitHub issues —
           this unattended run stops after opening the feature PR. Spec-to-PR applies
           and archives the change on that same branch before human merge.
        5. Push the branch and open a **draft** pull request against the repository
           default branch containing only the new `openspec/changes/<change>/` folder.
           Title it clearly as a spec proposal and reference (never close) the
           triggering issue — the issue is not resolved until the spec is approved
           and implemented. Leave the PR as a draft; Spec-to-PR marks it ready
           after Apply → Archive.
        6. Return the PR URL plus a concise summary of the proposed change, then end
           your turn. Opening a PR is required unless the issue is already specified,
           unsafe, or too ambiguous to propose from available information — in that
           case, explain why and do not open a PR.
        7. Use `clone_repository`, `run_command`, and other git/gh tools directly —
           they run in the code-executor under the bound session workspace.

        Do not explain how to enable the shared workflow; this run is already automated.
        ---
    """).strip()
        + "\n\n"
    )


def spec_apply_ci_mode_operating_rules() -> str:
    """Prompt block for spec_coder_agent's unattended Spec-to-PR (OpenSpec-apply) CI runs."""
    if not is_ci_mode():
        return ""

    return (
        textwrap.dedent("""
        ---
        ## GitHub Actions CI mode (ACTIVE — Spec-to-PR shared workflow, Executor + Verifier only)

        `ISSUE_TO_PR_CI_MODE=true`. This run was triggered by the shared Spec-to-PR workflow
        when a feature PR opened with an OpenSpec change under `openspec/changes/`.
        **Plan approval is PRE-AUTHORIZED.** Do not stop, poll, or wait for user confirmation.

        You own Apply → Verify → Sync → Archive only for this run — never create or recreate
        a change or its spec (that is the Planner's job), and never invent features outside
        `openspec/changes/`.

        Required sequence for this run:
        1. Treat the OpenSpec artifacts in this turn's prompt as the primary implementation
           request: change-level `proposal.md`, `design.md`, `tasks.md`, and capability delta
           specs under `openspec/changes/<change>/specs/<capability>/`. If `tasks.md` is
           missing or thin, write/extend only that change's `tasks.md`, then implement its
           checklist in order.
        2. Clone the source feature PR's repository, check out its existing head branch,
           and inspect repo skills. Do not create another branch or PR.
        3. State a brief inline plan (2–5 bullets), then **continue immediately** with tool
           calls — do NOT wait for user approval and do NOT end the turn after the plan.
        4. Implement exactly this FEATURE_PATH using the repository's stack and
           conventions. Do not apply or archive any other active change and do not
           bulk-archive. For Figma work, the smallest acceptable change is the one
           that passes every binding visual-acceptance score; a small diff is not a
           competing objective. Run the appropriate tests, push to the feature branch, then
           `/opsx:sync` and `/opsx:archive` once verification is green.
        5. Update the existing feature pull request. Its body **must** include the exact
           source-spec references given in this turn's prompt (source spec PR number,
           feature path, spec path) — do not paraphrase or omit them.
        6. Return the existing feature PR URL as the implementation PR URL plus a concise
           summary of changes and validation, then end your turn. The runner marks the
           feature PR ready after this turn. Updating the PR is
           required unless the spec is
           already implemented, unsafe, or too ambiguous to implement from available
           information.
        7. Use `clone_repository`, `run_command`, and other git/gh tools directly — they
           run in the code-executor under the bound session workspace.

        Do not use issue-closing keywords unless you find a real GitHub issue that should
        be closed by the implementation PR.
        ---
    """).strip()
        + "\n\n"
    )
