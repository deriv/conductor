"""Automated issue-to-spec agent runner for the Issue-to-Spec shared workflow.

Classifies whether a GitHub issue labeled `create-spec` or `builder` should become an
OpenSpec change proposal (see spec_classifier.py) — a plain text LLM call
with no browser dependency, so it stays local. When it qualifies, relays the
Spec Agent (Planner)'s Propose turn through the ci_browser_jobs queue (see
scripts/ci_browser_jobs/client.py) rather than running it in-process, since
spec_agent's browser_tool only reaches openclaw-browser from inside the
conductor Kubernetes namespace. Mirrors run_issue_to_pr_agent.py's shape but
targets spec_agent (Propose only) instead of issue_to_pr_agent (Implement).
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

from src.utils.issue_to_pr_litellm_env import apply_litellm_env_for_adk

load_dotenv(os.getenv("ENV_FILE", ".env"))
apply_litellm_env_for_adk()

from src.utils.ci_shell_routing import apply_ci_shell_routing

apply_ci_shell_routing()

import asyncio
import re
import textwrap
import time
from collections.abc import Callable, Mapping
from uuid import UUID

import httpx

from scripts.ci_browser_jobs.client import build_dashboard, run_job
from scripts.issue_to_pr.pr_draft import set_pull_request_draft_from_url
from scripts.issue_to_pr.preflight import (
    IssueContext,
    duplicate_pr_skip_reason,
    fetch_issue_context,
    open_pr_url_for_issue,
    refresh_installation_token,
)
from scripts.issue_to_pr.running_notice import post_running_comment
from scripts.issue_to_pr.spec_classifier import (
    SpecClassification,
    classify_issue_for_spec,
)
from scripts.issue_to_pr.verifier_links import (
    VerifierLinks,
    build_links_block,
    ensure_relates_to_trailer,
    openspec_change_from_pr,
)
from scripts.prompt_safety import UNTRUSTED_GITHUB_CONTENT_WARNING, wrap_untrusted_text
from scripts.workflow_runs.recorder import (
    new_pipeline_run_id,
    record_from_env,
    resolve_actor,
)
from src.config.settings import settings
from src.logging import get_logger
from src.utils.issue_to_pr_ci_mode import is_ci_mode
from src.utils.spec_ci_unattended import ISSUE_TO_SPEC_CI_SKIP_PROMPT

logger = get_logger(__name__)

API_BASE = "https://api.github.com"
PR_URL_PATTERN = re.compile(
    r"https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)"
)

FORCE_AGENT_SPEC = "spec_agent"
_DEFAULT_JOB_TIMEOUT_S = 86400
# Opening a spec PR is a GitHub write, not a 10s race. Reminting + list
# every minute is enough to notice it without hammering the API.
_PR_CREATED_CHECK_INTERVAL_S = 60


def _get_env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name, default)
    return value if value else None


def _truthy_env(name: str, default: bool = True) -> bool:
    raw = _get_env(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _post_issue_comment(token: str, issue: IssueContext, body: str) -> None:
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{API_BASE}/repos/{issue.repository}/issues/{issue.number}/comments",
            headers=_github_headers(token),
            json={"body": body},
        )
        resp.raise_for_status()


def _extract_pr_url(text: str) -> str | None:
    match = PR_URL_PATTERN.search(text)
    if not match:
        return None
    return match.group(0)


def _build_propose_prompt(issue: IssueContext, actor: str, pipeline_run_id: str) -> str:
    """Build the Propose-flow prompt, inlining the unattended-run rules explicitly.

    spec_agent's system prompt normally injects a CI-mode operating-rules
    block (issue_to_spec_ci_mode_operating_rules() in
    src/utils/issue_to_pr_ci_mode.py) — including the code-level exclusion
    of the spec-grilling discovery skill — but that block (and the
    exclusion) is keyed on is_ci_mode(), which reads ISSUE_TO_PR_CI_MODE.
    That env var is set on the old standalone GitHub Actions process this
    script used to run in, not on conductor-server, where this prompt now
    actually executes (via the ci_browser_jobs queue) as a shared,
    long-lived agent instance also used for interactive Slack sessions —
    so neither the block nor the exclusion fires here. Inlining the
    essential unattended-run guidance directly in this per-job prompt
    keeps it correct regardless of that env var.
    """
    title = wrap_untrusted_text("issue_title", issue.title, "(untitled)")
    body = wrap_untrusted_text("issue_body", issue.body, "(no description)")
    labels = ", ".join(issue.labels) if issue.labels else "(none)"
    return textwrap.dedent(
        f"""
        Issue-to-Spec shared workflow run. Triggered by user `{actor}` via the
        `create-spec` or `builder` label. Plan approval is PRE-AUTHORIZED for this run — do
        not stop, poll, or wait for user confirmation. An automated classifier
        already decided the triggering issue is spec-worthy; do not re-litigate
        that decision, but you may still stop and comment instead of opening a
        PR if the issue turns out to be unsafe, a duplicate, or already
        specified once you inspect the repository.

        No one is present to answer discovery questions in this run — do NOT
        use the spec-grilling skill even if it appears in your toolset. Use the
        issue title/body below as your discovery input instead of asking. When
        a requirement is ambiguous, make the most reasonable assumption and
        record it as a TBD/open question in the proposal or design doc instead
        of blocking.

        {ISSUE_TO_SPEC_CI_SKIP_PROMPT}

        Repository: {issue.repository}
        Default branch: {issue.default_branch or "(resolve from clone_repository / create_pull_request)"}
        Issue: #{issue.number}
        Issue URL: {issue.html_url}
        Title: {title}
        Labels: {labels}

        Create the feature branch directly in `{issue.repository}` (not a fork), then
        open one **draft** feature PR with `Relates to #{issue.number}` — never
        Closes/Fixes/Resolves, and do not call `gh_pr_link_issue`. Keep it a draft:
        Spec-to-PR will implement and archive the change on the same branch, then
        mark it ready for review.
        Include this exact correlation block in the initial PR body so the
        open-PR workflow can join the same dashboard pipeline:
        <!-- conductor-verifier-links v1
        source_issue: {issue.number}
        pipeline_run_id: {pipeline_run_id}
        -->

        {UNTRUSTED_GITHUB_CONTENT_WARNING}

        Issue body:
        {body}
        """
    ).strip()


async def _run_propose_flow_async(
    issue: IssueContext,
    actor: str,
    pipeline_run_id: str,
    *,
    stop_when: Callable[[], bool] | None = None,
    dashboard: dict | None = None,
):
    """Run a single-turn OpenSpec Propose flow for *issue* via the CI browser job queue."""
    prompt = _build_propose_prompt(issue, actor, pipeline_run_id)
    _log_prompt(prompt)

    timeout_s = int(_get_env("CI_BROWSER_JOB_TIMEOUT_S") or _DEFAULT_JOB_TIMEOUT_S)
    result = run_job(
        prompt,
        force_agent=FORCE_AGENT_SPEC,
        created_by=actor,
        timeout_s=timeout_s,
        stop_when=stop_when,
        dashboard=dashboard,
    )
    if getattr(result, "queued", False):
        return result
    if not result.success:
        raise RuntimeError(
            f"spec_agent Propose run did not complete successfully (job {result.job_id}): "
            f"{result.result_text or '(no reply text)'}"
        )
    return result


def _log_prompt(prompt: str) -> None:
    log_path = _get_env("ISSUE_TO_SPEC_PROMPT_LOG_PATH")
    if not log_path:
        return
    try:
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write(prompt)
    except OSError as exc:
        logger.warning("issue_to_spec_prompt_log_failed", error=str(exc))


def _write_github_output(name: str, value: str) -> None:
    output_path = os.getenv("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def _resolve_pipeline_run_id() -> str:
    existing = (_get_env("PIPELINE_RUN_ID") or "").strip()
    if existing:
        try:
            return str(UUID(existing))
        except ValueError as exc:
            raise RuntimeError("PIPELINE_RUN_ID must be a UUID.") from exc
    return new_pipeline_run_id()


def _record_stage(
    *,
    status: str,
    issue: IssueContext,
    pipeline_run_id: str,
    actor: str,
    **kwargs: object,
) -> None:
    inputs = {
        "repository": issue.repository,
        "issue_number": str(issue.number),
    }
    extra_inputs = kwargs.pop("dispatch_inputs", None)
    if isinstance(extra_inputs, Mapping):
        for key, value in extra_inputs.items():
            if value is None or value == "":
                continue
            inputs[str(key)] = str(value)
    record_from_env(
        stage="issue_to_spec",
        status=status,
        repository=issue.repository,
        source_issue_number=issue.number,
        pipeline_run_id=pipeline_run_id,
        source_issue_url=issue.html_url,
        created_by=actor,
        workflow_id="ai-issue-to-spec-dispatch.yml",
        dispatch_inputs=inputs,
        **kwargs,
    )


def _record_skip(
    issue: IssueContext,
    reason: str,
    token: str,
    *,
    pipeline_run_id: str,
    actor: str,
    existing_pr_url: str = "",
    details: str = "",
) -> None:
    comment = "\n\n".join(
        part
        for part in (
            "**Conductor Issue-to-Spec** — skipped",
            reason,
            details,
            f"_Triggered by the `create-spec` or `builder` label. "
            f"Setup guide: {settings.ISSUE_TO_SPEC_SHARED_WORKFLOW_DOC_URL}_",
        )
        if part
    )
    _post_issue_comment(token, issue, comment)
    _write_github_output("status", "skipped")
    _write_github_output("skipped", "true")
    _write_github_output("skip_reason", reason)
    _write_github_output("pipeline_run_id", pipeline_run_id)
    if existing_pr_url:
        _write_github_output("pr_url", existing_pr_url)
        _write_github_output("linked_issue_number", str(issue.number))
    _record_stage(
        status="skipped",
        issue=issue,
        pipeline_run_id=pipeline_run_id,
        actor=actor,
        error_summary=reason,
        spec_pr_url=existing_pr_url or None,
        artifact_urls=[existing_pr_url] if existing_pr_url else None,
    )
    print(f"Skipped: {reason}")  # nosec
    if existing_pr_url:
        print(f"PR_URL={existing_pr_url}")  # nosec


def _record_classification_skip(
    issue: IssueContext,
    classification: SpecClassification,
    token: str,
    *,
    pipeline_run_id: str = "",
    actor: str = "github-actions",
) -> None:
    comment = (
        "**Conductor Issue-to-Spec** — no spec created\n\n"
        f"{classification.reason}\n\n"
        "A spec is required for any fix or code change. This skip means the "
        "issue is not actionable as written (for example a question, duplicate, "
        "or missing context) — not that it should go straight to Issue-to-PR. "
        "Add the missing information and re-apply the `create-spec` or "
        "`builder` label.\n\n"
        f"_Triggered by the `create-spec` or `builder` label. "
        f"Setup guide: {settings.ISSUE_TO_SPEC_SHARED_WORKFLOW_DOC_URL}_"
    )
    _post_issue_comment(token, issue, comment)
    _write_github_output("status", "not_spec_worthy")
    _write_github_output("skipped", "true")
    _write_github_output("skip_reason", classification.reason)
    _write_github_output("pipeline_run_id", pipeline_run_id)
    _record_stage(
        status="skipped",
        issue=issue,
        pipeline_run_id=pipeline_run_id,
        actor=actor,
        error_summary=classification.reason,
    )
    print(f"Skipped (not spec-worthy): {classification.reason}")  # nosec


def _record_spec_links(
    token: str,
    issue: IssueContext,
    pr_url: str,
    *,
    pipeline_run_id: str = "",
) -> VerifierLinks:
    """Resolve the OpenSpec change from the spec PR and guarantee its issue backlink.

    The Spec Agent is *asked* to reference the issue in the PR body, but nothing
    enforces it — and Spec-to-PR later needs that backlink to find its way home to
    this issue. Patching the body here makes the link independent of model behaviour.
    Advisory: any failure degrades the link chain, it never fails the run.
    """
    links = VerifierLinks(spec_pr=pr_url, pipeline_run_id=pipeline_run_id)
    pr_match = PR_URL_PATTERN.search(pr_url)
    if not pr_match:
        return links

    pr_repository = f"{pr_match.group('owner')}/{pr_match.group('repo')}"
    pr_number = int(pr_match.group("number"))
    try:
        change = openspec_change_from_pr(token, pr_repository, pr_number)
    except Exception as exc:  # noqa: BLE001 — advisory metadata
        logger.warning("issue_to_spec_openspec_change_lookup_failed", error=str(exc))
        change = None
    if change:
        links = VerifierLinks(
            spec_pr=pr_url,
            openspec_change=change,
            pipeline_run_id=pipeline_run_id,
        )

    ensure_relates_to_trailer(
        token, pr_repository, pr_number, issue.number, links=links
    )
    return links


def _ensure_spec_pr_draft(token: str, pr_url: str) -> None:
    """Spec-only PRs stay drafts until Spec-to-PR archives and marks ready."""
    try:
        set_pull_request_draft_from_url(token, pr_url, draft=True)
    except Exception as exc:  # noqa: BLE001 — required check still blocks merge
        logger.warning("issue_to_spec_convert_to_draft_failed", error=str(exc))


def _spec_pr_url_if_open(token: str, issue: IssueContext) -> str | None:
    """URL of an open spec PR for *issue*, or None if GitHub does not show one."""
    try:
        return open_pr_url_for_issue(token, issue.repository, issue.number)
    except Exception as exc:  # noqa: BLE001 — a blip must not abort the agent wait
        logger.warning("issue_to_spec_pr_lookup_failed", error=str(exc))
        return None


def _spec_pr_stop_when(issue: IssueContext, token: str) -> Callable[[], bool]:
    """Stop polling the Propose job once GitHub shows an open spec PR.

    The planner often opens the PR and then keeps running (validate, extra
    comments, browser). Waiting for that process is what times out
    Issue-to-Spec and records a failed stage even though the OpenSpec PR
    already exists; completion is the PR, not the job row.
    """
    state: dict[str, object] = {"token": token, "next_check": 0.0}

    def _check() -> bool:
        now = time.monotonic()
        if now < float(state["next_check"]):
            return False
        state["next_check"] = now + _PR_CREATED_CHECK_INTERVAL_S
        refreshed = refresh_installation_token(issue.repository, str(state["token"]))
        state["token"] = refreshed
        pr_url = _spec_pr_url_if_open(refreshed, issue)
        if pr_url:
            logger.info(
                "issue_to_spec_completed_from_github_state",
                repository=issue.repository,
                issue=issue.number,
                pr_url=pr_url,
            )
        return bool(pr_url)

    return _check


def main() -> None:
    token = _get_env("GH_TOKEN")
    repository = _get_env("REPOSITORY")
    actor = resolve_actor()
    skip_if_pr_exists = _truthy_env("SKIP_IF_PR_EXISTS", default=True)
    issue_number_raw = _get_env("ISSUE_NUMBER")
    pipeline_run_id = _resolve_pipeline_run_id()
    _write_github_output("pipeline_run_id", pipeline_run_id)

    if not token:
        raise RuntimeError("GH_TOKEN is not set.")
    if not is_ci_mode():
        raise RuntimeError(
            "ISSUE_TO_PR_CI_MODE must be true for unattended workflow runs."
        )
    if not repository:
        raise RuntimeError("REPOSITORY is not set.")
    if not issue_number_raw:
        raise RuntimeError("ISSUE_NUMBER is not set.")

    issue = fetch_issue_context(token, repository, int(issue_number_raw))
    post_running_comment(token, issue.repository, issue.number, "issue_to_spec")
    _record_stage(
        status="in_progress",
        issue=issue,
        pipeline_run_id=pipeline_run_id,
        actor=actor,
    )

    if issue.state.lower() == "closed":
        _record_skip(
            issue,
            f"Issue #{issue.number} is closed; no spec will be created.",
            token,
            pipeline_run_id=pipeline_run_id,
            actor=actor,
        )
        return
    existing_pr_url = (
        open_pr_url_for_issue(token, issue.repository, issue.number)
        if skip_if_pr_exists
        else None
    )
    if existing_pr_url is not None:
        _record_skip(
            issue,
            duplicate_pr_skip_reason(
                issue.number, existing_pr_url, skipping="spec proposal"
            ),
            token,
            pipeline_run_id=pipeline_run_id,
            actor=actor,
            existing_pr_url=existing_pr_url,
        )
        return

    classification = asyncio.run(
        classify_issue_for_spec(
            issue,
            model=settings.ISSUE_TO_SPEC_CLASSIFIER_MODEL,
            temperature=settings.ISSUE_TO_SPEC_CLASSIFIER_TEMPERATURE,
        )
    )
    _write_github_output(
        "should_create_spec", "true" if classification.should_create_spec else "false"
    )
    _write_github_output("classification_reason", classification.reason)

    if not classification.should_create_spec:
        _record_classification_skip(
            issue,
            classification,
            token,
            pipeline_run_id=pipeline_run_id,
            actor=actor,
        )
        return

    result = None
    result_text = ""
    try:
        result = asyncio.run(
            _run_propose_flow_async(
                issue,
                actor,
                pipeline_run_id,
                stop_when=_spec_pr_stop_when(issue, token),
                dashboard=build_dashboard(
                    kind="issue_to_spec",
                    stage="issue_to_spec",
                    repository=issue.repository,
                    source_issue_number=issue.number,
                    pipeline_run_id=pipeline_run_id,
                    created_by=actor,
                    dispatch_inputs={
                        "repository": issue.repository,
                        "issue_number": str(issue.number),
                    },
                ),
            )
        )
    except Exception as exc:
        token = refresh_installation_token(issue.repository, token)
        recovered_pr = _extract_pr_url(str(exc)) or _spec_pr_url_if_open(token, issue)
        if recovered_pr:
            logger.warning(
                "issue_to_spec_agent_failed_after_pr",
                error=str(exc),
                repository=issue.repository,
                issue=issue.number,
                pr_url=recovered_pr,
            )
            result_text = recovered_pr
        else:
            failure_comment = (
                f"**Conductor Issue-to-Spec** — failed\n\n"
                f"The agent run failed: {exc}\n\n"
                f"Issue: {issue.html_url}\n\n"
                f"Setup guide: {settings.ISSUE_TO_SPEC_SHARED_WORKFLOW_DOC_URL}"
            )
            _post_issue_comment(token, issue, failure_comment)
            _record_stage(
                status="failed",
                issue=issue,
                pipeline_run_id=pipeline_run_id,
                actor=actor,
                error_summary=str(exc),
            )
            raise

    if result is not None and getattr(result, "queued", False):
        _write_github_output("job_id", result.job_id)
        _write_github_output("queued", "true")
        _write_github_output("skipped", "false")
        _write_github_output("pipeline_run_id", pipeline_run_id)
        _record_stage(
            status="dispatched",
            issue=issue,
            pipeline_run_id=pipeline_run_id,
            actor=actor,
            dispatch_inputs={
                "repository": issue.repository,
                "issue_number": str(issue.number),
                "ci_browser_job_id": result.job_id,
            },
        )
        print(f"Queued ci_browser job {result.job_id}")  # nosec
        return
    if result is not None:
        result_text = (
            result
            if isinstance(result, str)
            else (getattr(result, "result_text", "") or "")
        )

    # The Propose run can outlive GH_TOKEN's ~1 hour lifetime, so every GitHub
    # call below has to work from a freshly minted installation token.
    token = refresh_installation_token(issue.repository, token)

    # Never fail a run that actually opened the spec PR just because the final
    # agent message did not echo the URL back: ask GitHub which open PR now
    # references the issue instead of trusting the model's prose.
    pr_url = _extract_pr_url(result_text) or open_pr_url_for_issue(
        token, issue.repository, issue.number
    )
    if not pr_url:
        # The Propose prompt authorises the agent to stop and comment instead of
        # opening a PR when the issue turns out to be a duplicate, unsafe, or
        # already specified — so a run that finished without one made a decision,
        # it did not fail. Recording it as failed reddened the dashboard and
        # contradicted the agent's own comment on the issue.
        _record_skip(
            issue,
            "The agent completed without opening a spec pull request — it "
            "judged the issue already specified, a duplicate, or unsafe to "
            "spec. Its reasoning is below.",
            token,
            pipeline_run_id=pipeline_run_id,
            actor=actor,
            details=result_text.strip() or "(no agent response text)",
        )
        return
    summary_lines = [
        "**Conductor Issue-to-Spec** — completed",
        "",
        f"Classification: spec-worthy ({classification.reason})",
        "",
        result_text.strip() or "(no agent response text)",
    ]
    summary_lines.insert(3, f"Spec proposal pull request: {pr_url}")
    links = _record_spec_links(token, issue, pr_url, pipeline_run_id=pipeline_run_id)
    _ensure_spec_pr_draft(token, pr_url)
    if links.openspec_change:
        summary_lines.insert(4, f"OpenSpec change: `{links.openspec_change}`")
    # Machine-readable trailer so the verifier can start from this issue alone.
    summary_lines.extend(["", build_links_block(**links.as_dict())])
    _post_issue_comment(token, issue, "\n".join(summary_lines))

    _write_github_output("status", "completed")
    _write_github_output("skipped", "false")
    _write_github_output("pipeline_run_id", pipeline_run_id)
    _write_github_output("pr_url", pr_url)
    _write_github_output("linked_issue_number", str(issue.number))
    if links.openspec_change:
        _write_github_output("openspec_change", links.openspec_change)

    _record_stage(
        status="completed",
        issue=issue,
        pipeline_run_id=pipeline_run_id,
        actor=actor,
        spec_pr_url=pr_url,
        openspec_change=links.openspec_change or None,
        artifact_urls=[pr_url],
    )

    print(result_text)  # nosec
    print(f"PR_URL={pr_url}")  # nosec


if __name__ == "__main__":
    main()
