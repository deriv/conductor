"""Automated issue-to-PR agent runner for GitHub Actions shared workflow."""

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
import sys
import tempfile
import textwrap
import time
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING

import httpx

from scripts.ci_browser_jobs.client import build_dashboard, run_job
from scripts.issue_to_pr.changed_spec_paths import find_changed_spec_features
from scripts.issue_to_pr.pr_draft import (
    parse_pull_request_url,
    set_pull_request_draft_from_url,
)
from scripts.issue_to_pr.preflight import (
    IssueContext,
    fetch_issue_context,
    run_preflight,
)
from scripts.issue_to_pr.preflight import (
    refresh_installation_token as _refresh_token,
)
from scripts.issue_to_pr.running_notice import post_running_comment
from scripts.issue_to_pr.spec_context import (
    PullRequestContext,
    SpecChangeAlreadyArchived,
    SpecContext,
    SpecSourcePullRequestClosed,
    build_spec_automation_prompt,
    feature_path_from_spec_path,
    fetch_spec_context,
    is_ui_spec_context,
    list_pull_request_files,
    run_spec_preflight,
    spec_path_for_feature,
)
from scripts.issue_to_pr.verifier_links import (
    VerifierLinks,
    build_links_block,
    ensure_relates_to_trailer,
    parse_links_block,
    resolve_linked_issue,
)
from scripts.workflow_runs.recorder import (
    lookup_pipeline_by_spec_pr,
    lookup_pipeline_run_id,
    new_pipeline_run_id,
    record_from_env,
    resolve_actor,
)
from slack_orchestrator.callbacks.authorization_callback import (
    set_authorization_context,
)
from src.config.settings import settings
from src.cost.attribution import cost_attribution_state
from src.logging import bind_log_context, clear_log_context, get_logger
from src.tools.visual_acceptance_pr_tools import validate_visual_implementation_pr
from src.utils import github_app_auth
from src.utils.issue_to_pr_ci_mode import is_ci_mode
from src.utils.session_workspace import (
    bind_session_workspace,
    release_session_workspace,
)

if TYPE_CHECKING:
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService

logger = get_logger(__name__)

API_BASE = "https://api.github.com"
PR_URL_PATTERN = re.compile(
    r"https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)"
)

APP_NAME_ISSUE = "issue_to_pr_agent"
FORCE_AGENT_ISSUE = "issue_to_pr_agent"
FORCE_AGENT_SPEC_CODER = "spec_coder_agent"
FORCE_AGENT_SPEC_CODER_NON_UI = "spec_coder_agent_non_ui"
_DEFAULT_JOB_TIMEOUT_S = 86400
# Archive is a push, not a 10s race. Reminting + listFiles every minute is enough.
_PR_COMPLETE_CHECK_INTERVAL_S = 60
SESSION_SERVICE: InMemorySessionService | None = None
_issue_runner: Runner | None = None


def _get_session_service() -> InMemorySessionService:
    global SESSION_SERVICE
    if SESSION_SERVICE is None:
        from google.adk.sessions import InMemorySessionService

        SESSION_SERVICE = InMemorySessionService()
    return SESSION_SERVICE


def _get_issue_runner() -> Runner:
    global _issue_runner
    if _issue_runner is None:
        from google.adk.runners import Runner

        from issue_to_pr_agent.agent import build_agent
        from src.plugins.authorization_context import AuthorizationContextPlugin
        from src.plugins.context_summarization import ContextSummarizationPlugin
        from src.plugins.llm_usage_ledger import LlmUsageLedgerPlugin
        from src.plugins.reflect_and_retry import ReflectAndRetryPlugin

        _issue_runner = Runner(
            agent=build_agent(unattended_ci=True),
            session_service=_get_session_service(),
            app_name=APP_NAME_ISSUE,
            plugins=[
                AuthorizationContextPlugin(),
                ContextSummarizationPlugin(),
                LlmUsageLedgerPlugin(),
                ReflectAndRetryPlugin(),
            ],
        )
    return _issue_runner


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


def _post_comment(token: str, repository: str, number: int, body: str) -> None:
    """Comment on an issue or a pull request — GitHub uses one endpoint for both."""
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{API_BASE}/repos/{repository}/issues/{number}/comments",
            headers=_github_headers(token),
            json={"body": body},
        )
        resp.raise_for_status()


def _post_issue_comment(token: str, issue: IssueContext, body: str) -> None:
    _post_comment(token, issue.repository, issue.number, body)


def _post_pull_request_comment(
    token: str,
    repository: str,
    pr_number: int,
    body: str,
) -> None:
    _post_comment(token, repository, pr_number, body)


def _extract_pr_url(text: str) -> str | None:
    match = PR_URL_PATTERN.search(text)
    if not match:
        return None
    return match.group(0)


def _run_security_prepass(*, token: str, repository: str, pr_number: int) -> str:
    """Clone the PR's head commit into a temp dir and run static scanners.

    Returns a text summary for injection into the security review LLM prompt.
    The temp dir is cleaned up before this function returns.
    """
    from scripts.issue_to_pr.review_loop import run_local_security_scanners
    from scripts.pr_clone import clone_pr_head

    with tempfile.TemporaryDirectory(prefix="sec_prepass_") as tmpdir:
        clone_dir = os.path.join(tmpdir, "repo")
        clone_err = clone_pr_head(
            token=token,
            repository=repository,
            pr_number=pr_number,
            dest_dir=clone_dir,
        )
        if clone_err:
            logger.warning(
                "security_prepass_clone_failed", pr=pr_number, error=clone_err[:200]
            )
            return ""

        summary = run_local_security_scanners(clone_dir)
        logger.info("security_prepass_complete", pr=pr_number, summary_len=len(summary))
        return summary


async def _run_full_flow_async(issue: IssueContext, actor: str) -> str:
    """Run the agent for a single issue across two turns in one shared session.

    The model reliably ends its turn right after `create_pull_request` instead of
    self-continuing into the section 10 review-fix loop (it treats "PR created" as
    done, even though the prompt forbids stopping there). Relying on the model to
    continue is therefore unreliable, so once a PR exists we **deterministically**
    issue a second, review-focused turn in the same session. Sharing the session
    preserves the local clone/branch context the loop needs to push fixes.

    No external workflow dispatch is used for code review.
    """
    session_id = str(uuid.uuid4())
    user_id = f"github-actions-{actor or 'ci'}"
    set_authorization_context(
        allowed_agents=["issue_to_pr_agent"],
        user_email=f"{actor or 'github-actions'}+ci@users.noreply.github.com",
        access_level="write",
        session_id=session_id,
    )

    await _get_session_service().create_session(
        app_name=APP_NAME_ISSUE,
        user_id=user_id,
        session_id=session_id,
        state=cost_attribution_state(
            cost_source="github_actions",
            entrypoint="github_actions",
            workflow="issue-to-pr",
            actor_id=actor or "ci",
            actor_label=actor or "ci",
            repository=issue.repository,
        ),
    )
    # Bind the same per-session executor workspace adk_server.py binds for
    # interactive runs, so clone/checkout/bash tool calls in this CI-driven
    # run are confined to (and executed by) the code-executor container too.
    bind_session_workspace(session_id)
    bind_log_context(
        session_id=session_id,
        user_id=user_id,
        app_name=APP_NAME_ISSUE,
        entrypoint="github_actions",
        cost_source="github_actions",
        workflow="issue-to-pr",
        actor_id=actor or "ci",
        actor_label=actor or "ci",
    )
    try:
        impl_prompt = _build_automation_prompt(issue, actor)
        _log_prompt(impl_prompt)
        impl_result = await _run_turn(
            user_id, session_id, impl_prompt, runner=_get_issue_runner()
        )

        pr_url = _extract_pr_url(impl_result)
        if not pr_url:
            # No PR was created (issue already resolved / unsafe / blocked) — nothing
            # to review, so return the implementation turn's result unchanged.
            return impl_result

        pr_match = PR_URL_PATTERN.search(pr_url)
        pr_number = int(pr_match.group("number")) if pr_match else 0

        # Run a deterministic static scanner pre-pass on the PR branch so the
        # security review LLM receives concrete findings at prompt time.
        pre_scan_summary = ""
        gh_token = _get_env("GH_TOKEN")
        if settings.ISSUE_TO_PR_SECURITY_REVIEW_ENABLED and gh_token:
            pre_scan_summary = _run_security_prepass(
                token=_refresh_token(issue.repository, gh_token),
                repository=issue.repository,
                pr_number=pr_number,
            )

        from scripts.issue_to_pr.review_loop import run_review_fix_loop

        review_result = await run_review_fix_loop(
            repository=issue.repository,
            issue_number=issue.number,
            pr_url=pr_url,
            pr_number=pr_number,
            model=settings.ISSUE_TO_PR_AGENT_MODEL,
            temperature=settings.ISSUE_TO_PR_AGENT_TEMPERATURE,
            max_cycles=settings.ISSUE_TO_PR_MAX_REVIEW_CYCLES,
            run_fix_turn=lambda prompt: _run_turn(
                user_id, session_id, prompt, runner=_get_issue_runner()
            ),
            pre_scan_summary=pre_scan_summary,
        )
        return f"{impl_result}\n\n---\n\n### Code review (review-fix loop)\n\n{review_result}"
    finally:
        clear_log_context()
        release_session_workspace()
        await _get_session_service().delete_session(
            app_name=APP_NAME_ISSUE, user_id=user_id, session_id=session_id
        )


def _build_automation_prompt(issue: IssueContext, actor: str) -> str:
    """Dynamic issue data only — the CI-mode operating procedure lives in
    issue_to_pr_agent's own system prompt (ci_mode_operating_rules)."""
    labels = ", ".join(issue.labels) if issue.labels else "(none)"
    return textwrap.dedent(
        f"""
        Issue-to-PR shared workflow run (`conductor-fix` label). Triggered by user
        `{actor}`. Follow the CI-mode operating rules in your system prompt for
        the full procedure — do not wait for approval on this run. Creating a PR
        that references `Closes #{issue.number}` is required unless the issue is
        already resolved, closed, or unsafe to implement from available information.

        Repository: {issue.repository}
        Default branch: {issue.default_branch or "(resolve from clone_repository / create_pull_request)"}
        Issue: #{issue.number}
        Issue URL: {issue.html_url}
        Title: {issue.title}
        Labels: {labels}

        Issue body:
        {issue.body or "(no description)"}
        """
    ).strip()


def _log_prompt(prompt: str) -> None:
    log_path = _get_env("ISSUE_TO_PR_PROMPT_LOG_PATH")
    if not log_path:
        return
    try:
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write(prompt)
    except OSError as exc:
        logger.warning("issue_to_pr_prompt_log_failed", error=str(exc))


async def _run_turn(
    user_id: str,
    session_id: str,
    prompt: str,
    *,
    runner: Runner,
) -> str:
    """Run one agent turn in an existing session and return its final response text."""
    from google.genai import types

    final_response_text = "Agent did not produce a final response."

    content = types.Content(role="user", parts=[types.Part(text=prompt)])
    async for event in runner.run_async(
        user_id=user_id,
        session_id=session_id,
        new_message=content,
    ):
        if event.is_final_response():
            if event.content and event.content.parts:
                final_response_text = event.content.parts[0].text or final_response_text
            elif event.actions and event.actions.escalate:
                final_response_text = (
                    f"Agent escalated: {event.error_message or 'No specific message.'}"
                )
            break

    return final_response_text


async def _run_agent_async(
    prompt: str,
    actor: str,
    *,
    non_ui: bool = False,
    stop_when: Callable[[], bool] | None = None,
    dashboard: dict | None = None,
):
    """Run a single-turn Spec-based Coder flow via the CI browser job queue (spec mode).

    Relayed through the ci_browser_jobs queue rather than run in-process
    because spec_coder_agent registers browser_tool, which only reaches
    openclaw-browser from inside the conductor Kubernetes namespace.
    """
    timeout_s = int(_get_env("CI_BROWSER_JOB_TIMEOUT_S") or _DEFAULT_JOB_TIMEOUT_S)
    result = run_job(
        prompt,
        force_agent=(
            FORCE_AGENT_SPEC_CODER_NON_UI if non_ui else FORCE_AGENT_SPEC_CODER
        ),
        created_by=actor,
        timeout_s=timeout_s,
        stop_when=stop_when,
        dashboard=dashboard,
    )
    if getattr(result, "queued", False):
        return result
    if not result.success:
        raise RuntimeError(
            f"spec_coder_agent run did not complete successfully (job {result.job_id}): "
            f"{result.result_text or '(no reply text)'}"
        )
    return result


def _write_github_output(name: str, value: str) -> None:
    output_path = os.getenv("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def _check_run_from_env(repository: str) -> dict[str, str | int] | None:
    raw_id = (_get_env("CHECK_RUN_ID") or "").strip()
    if not raw_id.isdigit():
        return None
    owner, _, repo = repository.partition("/")
    if not owner or not repo:
        return None
    payload: dict[str, str | int] = {
        "id": int(raw_id),
        "owner": owner,
        "repo": repo,
    }
    head_sha = (_get_env("CHECK_HEAD_SHA") or "").strip()
    if head_sha:
        payload["head_sha"] = head_sha
    return payload


def _complete_check_run_from_env(
    *,
    conclusion: str,
    summary: str = "",
    token: str | None = None,
) -> None:
    """Close the consumer Check Run when submit skips or fails before enqueue."""
    repository = _get_env("REPOSITORY")
    check = _check_run_from_env(repository)
    if not check:
        return
    auth = token or _get_env("GH_TOKEN") or _get_env("GITHUB_TOKEN")
    if not auth:
        return
    try:
        check_id = int(check["id"])
    except (TypeError, ValueError):
        return
    owner = str(check.get("owner") or "")
    repo = str(check.get("repo") or "")
    if check_id < 1 or not owner or not repo:
        return
    title = {
        "success": "Spec-to-PR finished",
        "skipped": "Spec-to-PR skipped",
        "cancelled": "Spec-to-PR submit cancelled",
        "failure": "Spec-to-PR submit failed",
    }.get(conclusion, "Spec-to-PR stopped")
    try:
        response = httpx.patch(
            f"https://api.github.com/repos/{owner}/{repo}/check-runs/{check_id}",
            headers={
                "Authorization": f"Bearer {auth}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            json={
                "status": "completed",
                "conclusion": conclusion,
                "output": {
                    "title": title,
                    "summary": (summary or title)[:65000],
                },
            },
            timeout=30.0,
        )
    except Exception as exc:  # noqa: BLE001 — skip/fail must still record Builder
        logger.warning(
            "spec_to_pr_check_run_complete_failed",
            error_type=type(exc).__name__,
        )
        return
    if response.status_code >= 300:
        logger.warning(
            "spec_to_pr_check_run_complete_failed",
            status_code=response.status_code,
        )


def _record_skip(issue: IssueContext, reason: str, token: str) -> None:
    comment = (
        f"**Conductor Issue-to-PR** — skipped\n\n{reason}\n\n"
        f"_Triggered by the `conductor-fix` label. "
        f"Setup guide: {settings.ISSUE_TO_PR_SHARED_WORKFLOW_DOC_URL}_"
    )
    _post_issue_comment(token, issue, comment)
    _write_github_output("status", "skipped")
    _write_github_output("skipped", "true")
    _write_github_output("skip_reason", reason)
    print(f"Skipped: {reason}")  # nosec


def _ensure_feature_pr_ready(token: str, pr_url: str) -> None:
    """Spec-only drafts become mergeable after Apply → Archive completes."""
    try:
        set_pull_request_draft_from_url(token, pr_url, draft=False)
    except Exception as exc:  # noqa: BLE001 — runner still recorded the PR
        logger.warning("spec_to_pr_mark_ready_failed", error=str(exc))


def _post_spec_skip(
    token: str, repository: str, pr_number: int, feature_path: str, reason: str
) -> str:
    """Comment the skip on the source PR, set the job outputs, return the comment."""
    comment = (
        f"**Conductor Spec-to-PR** — skipped\n\n{reason}\n\n"
        f"_Feature path: `{feature_path}`. "
        f"Setup guide: {settings.ISSUE_TO_PR_SHARED_WORKFLOW_DOC_URL}_"
    )
    _post_pull_request_comment(token, repository, pr_number, comment)
    _write_github_output("status", "skipped")
    _write_github_output("skipped", "true")
    _write_github_output("skip_reason", reason)
    _complete_check_run_from_env(
        conclusion="skipped",
        summary=reason,
        token=token,
    )
    return comment


def _record_spec_skip(
    spec: SpecContext,
    reason: str,
    token: str,
    *,
    existing_pr_url: str = "",
    actor: str = "github-actions",
) -> None:
    comment = _post_spec_skip(
        token, spec.repository, spec.source_pr.number, spec.feature_path, reason
    )
    if existing_pr_url:
        _ensure_feature_pr_ready(token, existing_pr_url)
        _write_github_output("pr_url", existing_pr_url)
        print(f"PR_URL={existing_pr_url}")  # nosec

        try:
            issue_number = resolve_linked_issue(
                token, spec.repository, spec.source_pr.number
            )
        except Exception as exc:  # noqa: BLE001 — advisory linkage
            logger.warning("spec_to_pr_duplicate_issue_lookup_failed", error=str(exc))
            issue_number = None
        pipeline_run_id = _resolve_pipeline_run_id(
            token, spec, issue_number=issue_number or 0
        )
        if issue_number:
            _write_github_output("linked_issue_number", str(issue_number))
            if pipeline_run_id:
                _write_github_output("pipeline_run_id", pipeline_run_id)
            try:
                _post_comment(token, spec.repository, issue_number, comment)
            except Exception as exc:  # noqa: BLE001 — advisory reporting
                logger.warning(
                    "spec_to_pr_duplicate_issue_comment_failed",
                    issue=issue_number,
                    error=str(exc),
                )
            record_from_env(
                stage="spec_to_pr",
                status="skipped",
                repository=spec.repository,
                source_issue_number=issue_number,
                pipeline_run_id=pipeline_run_id or None,
                created_by=actor,
                workflow_id="ai-spec-to-pr-dispatch.yml",
                error_summary=reason,
                artifact_urls=[existing_pr_url],
                spec_pr_url=spec.source_pr.html_url,
                implementation_pr_url=existing_pr_url,
                openspec_change=spec.feature_path,
                dispatch_inputs={
                    "repository": spec.repository,
                    "pr_number": str(spec.source_pr.number),
                    "feature_path": spec.feature_path,
                },
            )
    print(f"Skipped: {reason}")  # nosec


def _spec_context_for_archived(
    repository: str, feature_path: str, source_pr: PullRequestContext
) -> SpecContext:
    """Enough SpecContext to record dashboard + issue links without re-reading files."""
    return SpecContext(
        repository=repository,
        feature_path=feature_path,
        spec_path=spec_path_for_feature(feature_path),
        spec_content="",
        artifacts=(),
        spec_diff="",
        file_status="archived",
        source_pr=source_pr,
    )


def _record_already_archived_spec(
    spec: SpecContext,
    reason: str,
    token: str,
    *,
    actor: str,
) -> None:
    """Same-branch impl already landed: close the dashboard row and unblock review."""
    pr_url = spec.source_pr.html_url
    comment = (
        f"**Conductor Spec-to-PR** — completed\n\n"
        f"{reason}\n\n"
        f"Implementation pull request: {pr_url}\n\n"
        f"_Feature path: `{spec.feature_path}`. "
        f"Setup guide: {settings.ISSUE_TO_PR_SHARED_WORKFLOW_DOC_URL}_"
    )
    _post_pull_request_comment(token, spec.repository, spec.source_pr.number, comment)
    _ensure_feature_pr_ready(token, pr_url)

    issue_number = _resolve_linked_issue_number(token, spec)
    pipeline_run_id = _resolve_pipeline_run_id(token, spec, issue_number=issue_number)
    linked_issue = _record_implementation_on_issue(
        token=token,
        spec=spec,
        pr_url=pr_url,
        pipeline_run_id=pipeline_run_id,
        issue_number=issue_number,
    )
    issue_for_record = linked_issue or issue_number

    _write_github_output("status", "completed")
    _write_github_output("skipped", "false")
    _write_github_output("feature_path", spec.feature_path)
    _write_github_output("spec_path", spec.spec_path)
    _write_github_output("source_pr_number", str(spec.source_pr.number))
    _write_github_output("pr_url", pr_url)
    if pipeline_run_id:
        _write_github_output("pipeline_run_id", pipeline_run_id)
    if issue_for_record:
        _write_github_output("linked_issue_number", str(issue_for_record))

    if pipeline_run_id and issue_for_record:
        record_from_env(
            stage="spec_to_pr",
            status="completed",
            repository=spec.repository,
            source_issue_number=issue_for_record,
            pipeline_run_id=pipeline_run_id,
            created_by=actor,
            workflow_id="ai-spec-to-pr-dispatch.yml",
            openspec_change=spec.feature_path,
            spec_pr_url=pr_url,
            implementation_pr_url=pr_url,
            artifact_urls=[pr_url],
            dispatch_inputs={
                "repository": spec.repository,
                "pr_number": str(spec.source_pr.number),
                "feature_path": spec.feature_path,
            },
        )

    _complete_check_run_from_env(
        conclusion="success",
        summary=reason,
        token=token,
    )
    from src.ci_browser_jobs.complete import _dispatch_spec_to_pr_review

    _dispatch_spec_to_pr_review(
        {
            "repository": spec.repository,
            "pr_number": spec.source_pr.number,
            "feature_path": spec.feature_path,
            "openspec_change": spec.feature_path,
            "created_by": actor,
            "pipeline_run_id": pipeline_run_id or "",
            "source_issue_number": issue_for_record or "",
        },
        cycle_start=1,
    )
    print(f"Skipped: {reason}")  # nosec
    print(f"PR_URL={pr_url}")  # nosec


def _run_issue_mode(
    *,
    token: str,
    repository: str,
    issue_number_raw: str | None,
    actor: str,
    skip_if_pr_exists: bool,
) -> None:
    if not issue_number_raw:
        raise RuntimeError("ISSUE_NUMBER is not set.")

    issue_number = int(issue_number_raw)
    issue = fetch_issue_context(token, repository, issue_number)

    preflight = run_preflight(
        issue,
        skip_if_pr_exists=skip_if_pr_exists,
        token=token,
    )
    if preflight.skip:
        _record_skip(issue, preflight.reason, token)
        return

    try:
        timeout_s = int(_get_env("CI_BROWSER_JOB_TIMEOUT_S") or _DEFAULT_JOB_TIMEOUT_S)
        result = run_job(
            _build_automation_prompt(issue, actor),
            force_agent=FORCE_AGENT_ISSUE,
            created_by=actor,
            timeout_s=timeout_s,
            dashboard=build_dashboard(
                kind="issue_to_pr",
                stage="issue_to_pr",
                repository=issue.repository,
                source_issue_number=issue.number,
                created_by=actor,
            ),
        )
        if getattr(result, "queued", False):
            _write_github_output("job_id", result.job_id)
            _write_github_output("queued", "true")
            _write_github_output("status", "queued")
            print(f"Queued ci_browser job {result.job_id}")  # nosec
            return
        if not result.success:
            raise RuntimeError(result.result_text or "Agent failed")
        result_text = result.result_text
    except Exception as exc:
        token = _refresh_token(issue.repository, token)
        failure_comment = (
            f"**Conductor Issue-to-PR** — failed\n\n"
            f"The agent run failed: {exc}\n\n"
            f"Issue: {issue.html_url}\n\n"
            f"Setup guide: {settings.ISSUE_TO_PR_SHARED_WORKFLOW_DOC_URL}"
        )
        _post_issue_comment(token, issue, failure_comment)
        raise

    if not finalize_queued_issue_to_pr(
        repository=issue.repository,
        issue_number=issue.number,
        actor=actor,
        agent_status="completed",
        result_text=result_text,
        issue=issue,
        token=token,
    ):
        raise RuntimeError(
            "The agent finished without creating or returning the required pull "
            "request URL."
        )


def finalize_queued_issue_to_pr(
    *,
    repository: str,
    issue_number: int,
    actor: str,
    agent_status: str,
    result_text: str,
    issue: IssueContext | None = None,
    token: str | None = None,
) -> bool:
    """Comment the issue after the poller finishes the implement turn."""
    if not repository or issue_number < 1:
        return False
    token = token or github_app_auth.resolve_token(repository.split("/", 1)[0])
    if not token:
        logger.warning("issue_to_pr_finalize_skipped", reason="no_github_token")
        return False
    token = _refresh_token(repository, token)
    if issue is None:
        try:
            issue = fetch_issue_context(token, repository, issue_number)
        except Exception:  # noqa: BLE001
            issue = IssueContext(
                repository=repository,
                number=issue_number,
                title="",
                body="",
                html_url=f"https://github.com/{repository}/issues/{issue_number}",
                state="open",
                labels=[],
                default_branch="",
            )
    if agent_status != "completed":
        _post_issue_comment(
            token,
            issue,
            (
                f"**Conductor Issue-to-PR** — failed\n\n"
                f"The agent run failed: {result_text or 'Agent failed'}\n\n"
                f"Issue: {issue.html_url}\n\n"
                f"Setup guide: {settings.ISSUE_TO_PR_SHARED_WORKFLOW_DOC_URL}"
            ),
        )
        return False
    pr_url = _extract_pr_url(result_text)
    if not pr_url:
        failure = (
            "The agent finished without creating or returning the required pull "
            "request URL."
        )
        _post_issue_comment(
            token,
            issue,
            (
                f"**Conductor Issue-to-PR** — failed\n\n{failure}\n\n"
                f"Issue: {issue.html_url}\n\n"
                f"Agent response:\n\n{result_text.strip() or '(no response)'}"
            ),
        )
        _write_github_output("status", "failed")
        _write_github_output("skipped", "false")
        return False
    summary_lines = [
        "**Conductor Issue-to-PR** — completed",
        "",
        f"Pull request: {pr_url}",
        result_text.strip() or "(no agent response text)",
    ]
    _post_issue_comment(token, issue, "\n".join(summary_lines))
    _write_github_output("status", "completed")
    _write_github_output("skipped", "false")
    _write_github_output("pr_url", pr_url)
    print(result_text)  # nosec
    print(f"PR_URL={pr_url}")  # nosec
    return True


def _record_implementation_on_issue(
    *,
    token: str,
    spec: SpecContext,
    pr_url: str | None,
    pipeline_run_id: str = "",
    issue_number: int = 0,
) -> int | None:
    """Post the implemented feature PR back on its source issue.

    Spec-to-PR updates the open source PR in place. The issue remains the loop's
    tracker and the verifier's input, so record the same PR as both the spec and
    implementation link. Returns the issue number when one was found.

    Always upgrades the feature PR body to `Closes #N` when an issue is known —
    that patch must not depend on the issue comment succeeding, or a 403/timeout
    on the comment would leave the PR as `Relates to #N` and merging would not
    close the issue.
    """
    if not pr_url:
        return None

    linked_issue = issue_number if issue_number > 0 else 0
    if not linked_issue:
        linked_issue = _resolve_linked_issue_number(token, spec)
    if not linked_issue:
        logger.info(
            "spec_to_pr_no_linked_issue",
            repository=spec.repository,
            source_pr=spec.source_pr.number,
        )
        return None

    # Patch the PR that carries the implementation (usually the same as source_pr
    # in the single-branch flow). Prefer the recorded URL so a mistyped agent
    # echo cannot leave Closes on the wrong number.
    feature_pr_url = pr_url
    feature_pr_number = spec.source_pr.number
    parsed = parse_pull_request_url(pr_url)
    if parsed is not None:
        parsed_repo, parsed_number = parsed
        if parsed_repo.lower() == spec.repository.lower():
            feature_pr_number = parsed_number
        else:
            feature_pr_url = spec.source_pr.html_url

    body = "\n".join(
        [
            "**Conductor Spec-to-PR** — implementation opened",
            "",
            f"Implementation pull request: {feature_pr_url}",
            f"Spec pull request: {spec.source_pr.html_url}",
            f"OpenSpec change: `{spec.feature_path}`",
            "",
            build_links_block(
                implementation_pr=feature_pr_url,
                spec_pr=spec.source_pr.html_url,
                openspec_change=spec.feature_path,
                pipeline_run_id=pipeline_run_id or None,
            ),
        ]
    )
    try:
        _post_comment(token, spec.repository, linked_issue, body)
    except Exception as exc:  # noqa: BLE001 — advisory linkage
        logger.warning(
            "spec_to_pr_issue_comment_failed", issue=linked_issue, error=str(exc)
        )

    # The feature PR now carries the implementation, so upgrade its `Relates to #N`
    # backlink to `Closes #N`: merging it is what resolves the issue, and GitHub's
    # native auto-close is the only mechanism that needs no consumer-repo workflow.
    ensure_relates_to_trailer(
        token,
        spec.repository,
        feature_pr_number,
        linked_issue,
        links=VerifierLinks(
            implementation_pr=feature_pr_url,
            openspec_change=spec.feature_path,
        ),
    )
    return linked_issue


def _resolve_linked_issue_number(token: str, spec: SpecContext) -> int:
    try:
        found = resolve_linked_issue(token, spec.repository, spec.source_pr.number)
    except Exception as exc:  # noqa: BLE001 — advisory linkage
        logger.warning("spec_to_pr_linked_issue_lookup_failed", error=str(exc)[:200])
        found = None
    if isinstance(found, int) and found > 0:
        return found
    row = lookup_pipeline_by_spec_pr(spec.source_pr.html_url)
    if not row:
        return 0
    issue = row.get("source_issue_number")
    return issue if isinstance(issue, int) and issue > 0 else 0


def _resolve_pipeline_run_id(
    token: str, spec: SpecContext, issue_number: int = 0
) -> str:
    """Env, PR marker, then the dashboard row Slack already wrote — else mint.

    Auto-triggered spec-to-pr does not receive pipeline_run_id (the org
    caller only knows the feature PR). Slack spec-agent writes the dashboard
    row after opening that PR, so look it up rather than skip recording.
    """
    existing = (_get_env("PIPELINE_RUN_ID") or "").strip()
    if existing:
        return existing
    try:
        links = parse_links_block(spec.source_pr.body or "")
        if links.pipeline_run_id:
            return links.pipeline_run_id
    except Exception:  # nosec B110  # noqa: BLE001
        pass
    if issue_number:
        found = lookup_pipeline_run_id(spec.repository, issue_number)
        if found:
            return found
        return new_pipeline_run_id()
    row = lookup_pipeline_by_spec_pr(spec.source_pr.html_url)
    if row:
        run_id = row.get("pipeline_run_id")
        if isinstance(run_id, str) and run_id:
            return run_id
    return ""


def _assert_feature_pr_completed(token: str, spec: SpecContext, pr_url: str) -> None:
    """Require implementation and archive on the original feature PR."""
    if pr_url.rstrip("/") != spec.source_pr.html_url.rstrip("/"):
        raise RuntimeError(
            "Spec-based Coder created a second pull request instead of updating "
            f"{spec.source_pr.html_url}."
        )
    files = list_pull_request_files(token, spec.repository, spec.source_pr.number)
    active_paths = find_changed_spec_features(files, include_archive=False)
    expected_change = spec.feature_path.split("/")[2]
    if any(path.split("/")[2] == expected_change for path in active_paths):
        raise RuntimeError(
            f"OpenSpec change {expected_change} is still active on the feature PR; "
            "Apply, Verify, Sync, and Archive must complete before merge."
        )


def _feature_pr_is_complete(token: str, spec: SpecContext) -> bool:
    """True when GitHub already shows implementation + archive on the feature PR."""
    try:
        _assert_feature_pr_completed(token, spec, spec.source_pr.html_url)
    except Exception:  # noqa: BLE001 — a blip must not abort the agent wait
        return False
    return True


def _pr_archive_stop_when(spec: SpecContext, token: str) -> Callable[[], bool]:
    """Stop polling the coder job once the feature PR is archived on GitHub.

    The agent often pushes Apply → Archive and then keeps running (verify,
    browser, redeploy). Waiting for that process is what times out Spec-to-PR
    and leaves the PR a draft; completion is the PR state, not the job row.
    """
    state: dict[str, object] = {"token": token, "next_check": 0.0}

    def _check() -> bool:
        now = time.monotonic()
        if now < float(state["next_check"]):
            return False
        state["next_check"] = now + _PR_COMPLETE_CHECK_INTERVAL_S
        refreshed = _refresh_token(spec.repository, str(state["token"]))
        state["token"] = refreshed
        complete = _feature_pr_is_complete(refreshed, spec)
        if complete:
            logger.info(
                "spec_to_pr_completed_from_github_state",
                repository=spec.repository,
                pr_number=spec.source_pr.number,
            )
        return complete

    return _check


def finalize_if_archived() -> None:
    """Mark the feature PR ready when archive already landed (cancel/failure hook)."""
    token = _get_env("GH_TOKEN")
    repository = _get_env("REPOSITORY")
    feature_path = _get_env("FEATURE_PATH")
    source_pr_raw = _get_env("SOURCE_PR_NUMBER") or _get_env("PR_NUMBER")
    if not token or not repository or not feature_path or not source_pr_raw:
        raise RuntimeError(
            "REPOSITORY, FEATURE_PATH, SOURCE_PR_NUMBER, and GH_TOKEN are required."
        )
    token = _refresh_token(repository, token)
    try:
        spec = fetch_spec_context(token, repository, int(source_pr_raw), feature_path)
    except SpecChangeAlreadyArchived as exc:
        pr_url = (exc.source_pr.html_url if exc.source_pr else "") or (
            f"https://github.com/{repository}/pull/{int(source_pr_raw)}"
        )
        _ensure_feature_pr_ready(token, pr_url)
        _complete_check_run_from_env(
            conclusion="success",
            summary="OpenSpec change already archived.",
            token=token,
        )
        print(f"PR_URL={pr_url}")  # nosec
        return
    if _feature_pr_is_complete(token, spec):
        _ensure_feature_pr_ready(token, spec.source_pr.html_url)
        _complete_check_run_from_env(
            conclusion="success",
            summary="Feature PR already implemented.",
            token=token,
        )
        print(f"PR_URL={spec.source_pr.html_url}")  # nosec
        return
    _complete_check_run_from_env(
        conclusion="cancelled",
        summary="Submit stopped before enqueue.",
        token=token,
    )
    print("Feature PR is still an active OpenSpec change; left as draft.")  # nosec


def _run_spec_mode(
    *,
    spec: SpecContext,
    token: str,
    actor: str,
) -> None:
    prompt = build_spec_automation_prompt(spec, actor)
    _log_prompt(prompt)
    issue_number = _resolve_linked_issue_number(token, spec)
    pipeline_run_id = _resolve_pipeline_run_id(token, spec, issue_number)
    dispatch_inputs = {
        "repository": spec.repository,
        "pr_number": str(spec.source_pr.number),
        "feature_path": spec.feature_path,
    }
    if issue_number:
        post_running_comment(token, spec.repository, issue_number, "spec_to_pr")
    if pipeline_run_id and issue_number:
        record_from_env(
            stage="spec_to_pr",
            status="in_progress",
            repository=spec.repository,
            source_issue_number=issue_number,
            pipeline_run_id=pipeline_run_id,
            created_by=actor,
            workflow_id="ai-spec-to-pr-dispatch.yml",
            openspec_change=spec.feature_path,
            spec_pr_url=spec.source_pr.html_url,
            dispatch_inputs=dispatch_inputs,
        )

    check_run = _check_run_from_env(spec.repository)
    dashboard = build_dashboard(
        kind="spec_to_pr",
        stage="spec_to_pr",
        repository=spec.repository,
        source_issue_number=issue_number,
        pipeline_run_id=pipeline_run_id or "",
        created_by=actor,
        pr_number=spec.source_pr.number,
        feature_path=spec.feature_path,
        openspec_change=spec.feature_path,
        spec_pr_url=spec.source_pr.html_url,
        dispatch_inputs=dispatch_inputs,
        check_run=check_run,
    )

    result = None
    try:
        result = asyncio.run(
            _run_agent_async(
                prompt,
                actor,
                non_ui=not is_ui_spec_context(spec),
                stop_when=_pr_archive_stop_when(spec, token),
                dashboard=dashboard,
            )
        )
    except Exception as exc:
        token = _refresh_token(spec.repository, token)
        if _feature_pr_is_complete(token, spec):
            logger.warning(
                "spec_to_pr_agent_failed_after_archive",
                error=str(exc),
                repository=spec.repository,
                pr_number=spec.source_pr.number,
            )
            result_text = spec.source_pr.html_url
        else:
            failure_comment = (
                f"**Conductor Spec-to-PR** — failed\n\n"
                f"The agent run failed: {exc}\n\n"
                f"Source PR: {spec.source_pr.html_url}\n"
                f"Feature path: `{spec.feature_path}`\n"
                f"Spec path: `{spec.spec_path}`\n\n"
                f"Setup guide: {settings.ISSUE_TO_PR_SHARED_WORKFLOW_DOC_URL}"
            )
            try:
                _post_pull_request_comment(
                    token,
                    spec.repository,
                    spec.source_pr.number,
                    failure_comment,
                )
            except Exception as comment_exc:
                print(  # nosec
                    f"Warning: failed to post spec failure comment: {comment_exc}",
                    file=sys.stderr,
                )
            if pipeline_run_id and issue_number:
                record_from_env(
                    stage="spec_to_pr",
                    status="failed",
                    repository=spec.repository,
                    source_issue_number=issue_number,
                    pipeline_run_id=pipeline_run_id,
                    error_summary=str(exc),
                    openspec_change=spec.feature_path,
                    spec_pr_url=spec.source_pr.html_url,
                )
            raise

    if result is not None and getattr(result, "queued", False):
        _write_github_output("job_id", result.job_id)
        _write_github_output("queued", "true")
        _write_github_output("skipped", "false")
        if pipeline_run_id:
            _write_github_output("pipeline_run_id", pipeline_run_id)
        if issue_number:
            _write_github_output("linked_issue_number", str(issue_number))
        if pipeline_run_id and issue_number:
            record_from_env(
                stage="spec_to_pr",
                status="dispatched",
                repository=spec.repository,
                source_issue_number=issue_number,
                pipeline_run_id=pipeline_run_id,
                created_by=actor,
                workflow_id="ai-spec-to-pr-dispatch.yml",
                openspec_change=spec.feature_path,
                spec_pr_url=spec.source_pr.html_url,
                dispatch_inputs={**dispatch_inputs, "ci_browser_job_id": result.job_id},
            )
        print(f"Queued ci_browser job {result.job_id}")  # nosec
        return
    if result is not None:
        result_text = (
            result
            if isinstance(result, str)
            else (getattr(result, "result_text", "") or "")
        )

    token = _refresh_token(spec.repository, token)
    # Spec mode updates spec.source_pr in place, so the required URL is already
    # known before the agent runs; the agent echoing it is presentation, not
    # evidence. Whether the implementation actually landed stays fail-closed via
    # _assert_feature_pr_completed reading the PR's files from GitHub.
    pr_url = _extract_pr_url(result_text) or spec.source_pr.html_url
    try:
        _assert_feature_pr_completed(token, spec, pr_url)
    except RuntimeError as exc:
        reason = str(exc)
        _post_pull_request_comment(
            token,
            spec.repository,
            spec.source_pr.number,
            (
                f"**Conductor Spec-to-PR** — failed\n\n{reason}\n\n"
                f"Feature path: `{spec.feature_path}`"
            ),
        )
        if pipeline_run_id and issue_number:
            record_from_env(
                stage="spec_to_pr",
                status="failed",
                repository=spec.repository,
                source_issue_number=issue_number,
                pipeline_run_id=pipeline_run_id,
                error_summary=reason,
                openspec_change=spec.feature_path,
                spec_pr_url=spec.source_pr.html_url,
            )
        raise
    visual_gate = validate_visual_implementation_pr(token, spec, pr_url)
    if not visual_gate["ok"]:
        reason = "; ".join(visual_gate["errors"])
        failure_comment = (
            "**Conductor Spec-to-PR — visual gate failed**\n\n"
            f"Implementation pull request: {pr_url}\n\n"
            f"{reason}\n\n"
            "The implementation PR must remain unmergeable until one isolated "
            "OpenSpec change contains complete, passing visual evidence."
        )
        _post_pull_request_comment(
            token, spec.repository, spec.source_pr.number, failure_comment
        )
        if pipeline_run_id and issue_number:
            record_from_env(
                stage="spec_to_pr",
                status="failed",
                repository=spec.repository,
                source_issue_number=issue_number,
                pipeline_run_id=pipeline_run_id,
                error_summary=reason,
                implementation_pr_url=pr_url,
                spec_pr_url=spec.source_pr.html_url,
                openspec_change=spec.feature_path,
            )
        raise RuntimeError(f"visual acceptance gate failed: {reason}")
    _ensure_feature_pr_ready(token, pr_url)
    summary_lines = [
        "**Conductor Spec-to-PR** — completed",
        "",
        f"Implementation pull request: {pr_url}",
        result_text.strip() or "(no agent response text)",
    ]
    if visual_gate.get("skipped_reason"):
        summary_lines.append("")
        summary_lines.append(
            f"Visual acceptance gate skipped: {visual_gate['skipped_reason']}"
        )
    _post_pull_request_comment(
        token,
        spec.repository,
        spec.source_pr.number,
        "\n".join(summary_lines),
    )

    linked_issue = _record_implementation_on_issue(
        token=token,
        spec=spec,
        pr_url=pr_url,
        pipeline_run_id=pipeline_run_id,
        issue_number=issue_number,
    )
    issue_for_record = linked_issue or issue_number
    if not pipeline_run_id and issue_for_record:
        pipeline_run_id = _resolve_pipeline_run_id(token, spec, issue_for_record)

    _write_github_output("status", "completed")
    _write_github_output("skipped", "false")
    _write_github_output("feature_path", spec.feature_path)
    _write_github_output("spec_path", spec.spec_path)
    _write_github_output("source_pr_number", str(spec.source_pr.number))
    if pipeline_run_id:
        _write_github_output("pipeline_run_id", pipeline_run_id)
    _write_github_output("pr_url", pr_url)
    if linked_issue:
        _write_github_output("linked_issue_number", str(linked_issue))

    if pipeline_run_id and issue_for_record:
        record_from_env(
            stage="spec_to_pr",
            status="completed",
            repository=spec.repository,
            source_issue_number=issue_for_record,
            pipeline_run_id=pipeline_run_id,
            created_by=actor,
            workflow_id="ai-spec-to-pr-dispatch.yml",
            openspec_change=spec.feature_path,
            spec_pr_url=spec.source_pr.html_url,
            implementation_pr_url=pr_url,
            artifact_urls=[pr_url],
            dispatch_inputs={
                "repository": spec.repository,
                "pr_number": str(spec.source_pr.number),
                "feature_path": spec.feature_path,
            },
        )

    print(result_text)  # nosec
    print(f"PR_URL={pr_url}")  # nosec


def finalize_queued_spec_to_pr(
    *,
    repository: str,
    pr_number: int,
    feature_path: str,
    pipeline_run_id: str,
    actor: str,
    agent_status: str,
    result_text: str,
    source_issue_number: int | None,
) -> bool:
    """Mark the feature PR ready and record the dashboard row after the agent exits.

    Returns True when implementation landed so the review loop can start.
    """
    if not repository or pr_number < 1 or not feature_path:
        return False
    token = github_app_auth.resolve_token(repository.split("/", 1)[0])
    if not token:
        logger.warning("spec_to_pr_finalize_skipped", reason="no_github_token")
        return False
    token = _refresh_token(repository, token)

    def _fail(reason: str) -> bool:
        if pipeline_run_id and source_issue_number:
            record_from_env(
                stage="spec_to_pr",
                status="failed",
                repository=repository,
                source_issue_number=source_issue_number,
                pipeline_run_id=pipeline_run_id,
                created_by=actor,
                workflow_id="ai-spec-to-pr-dispatch.yml",
                error_summary=reason,
                openspec_change=feature_path,
            )
        return False

    try:
        spec = fetch_spec_context(token, repository, pr_number, feature_path)
    except SpecChangeAlreadyArchived as exc:
        pr_url = (exc.source_pr.html_url if exc.source_pr else "") or (
            f"https://github.com/{repository}/pull/{pr_number}"
        )
        _ensure_feature_pr_ready(token, pr_url)
        if pipeline_run_id and source_issue_number:
            record_from_env(
                stage="spec_to_pr",
                status="completed",
                repository=repository,
                source_issue_number=source_issue_number,
                pipeline_run_id=pipeline_run_id,
                created_by=actor,
                workflow_id="ai-spec-to-pr-dispatch.yml",
                openspec_change=feature_path,
                spec_pr_url=pr_url,
                implementation_pr_url=pr_url,
                artifact_urls=[pr_url],
            )
        return True
    except Exception as exc:  # noqa: BLE001
        return _fail(str(exc))

    pr_url = spec.source_pr.html_url
    if agent_status == "failed" and not _feature_pr_is_complete(token, spec):
        return _fail(result_text or "Spec-to-PR agent failed")
    try:
        _assert_feature_pr_completed(token, spec, pr_url)
    except RuntimeError as exc:
        return _fail(str(exc))
    visual_gate = validate_visual_implementation_pr(token, spec, pr_url)
    if not visual_gate["ok"]:
        return _fail("; ".join(visual_gate["errors"]))
    _ensure_feature_pr_ready(token, pr_url)
    if pipeline_run_id:
        _record_implementation_on_issue(
            token=token,
            spec=spec,
            pr_url=pr_url,
            pipeline_run_id=pipeline_run_id,
            issue_number=source_issue_number or 0,
        )
        if source_issue_number:
            record_from_env(
                stage="spec_to_pr",
                status="completed",
                repository=repository,
                source_issue_number=source_issue_number,
                pipeline_run_id=pipeline_run_id,
                created_by=actor,
                workflow_id="ai-spec-to-pr-dispatch.yml",
                openspec_change=feature_path,
                spec_pr_url=spec.source_pr.html_url,
                implementation_pr_url=pr_url,
                artifact_urls=[pr_url],
            )
    return True


def main() -> None:
    token = _get_env("GH_TOKEN")
    repository = _get_env("REPOSITORY")
    actor = resolve_actor()
    skip_if_pr_exists = _truthy_env("SKIP_IF_PR_EXISTS", default=True)

    if not token:
        raise RuntimeError("GH_TOKEN is not set.")
    if not is_ci_mode():
        raise RuntimeError(
            "ISSUE_TO_PR_CI_MODE must be true for unattended workflow runs."
        )
    if not repository:
        raise RuntimeError("REPOSITORY is not set.")

    feature_path = _get_env("FEATURE_PATH")
    legacy_spec_path = _get_env("SPEC_PATH")
    if feature_path or legacy_spec_path:
        resolved_feature_path = feature_path or feature_path_from_spec_path(
            legacy_spec_path or ""
        )
        source_pr_number_raw = _get_env("SOURCE_PR_NUMBER") or _get_env("PR_NUMBER")
        if not source_pr_number_raw:
            raise RuntimeError("SOURCE_PR_NUMBER is not set.")
        try:
            spec = fetch_spec_context(
                token,
                repository,
                int(source_pr_number_raw),
                resolved_feature_path,
                known_head_sha=_get_env("SOURCE_HEAD_SHA"),
            )
        except SpecSourcePullRequestClosed as exc:
            _post_spec_skip(
                token,
                repository,
                int(source_pr_number_raw),
                resolved_feature_path,
                str(exc),
            )
            print(f"Skipped: {exc}")  # nosec
            return
        except SpecChangeAlreadyArchived as exc:
            if exc.source_pr is None:
                _post_spec_skip(
                    token,
                    repository,
                    int(source_pr_number_raw),
                    resolved_feature_path,
                    str(exc),
                )
                print(f"Skipped: {exc}")  # nosec
                return
            _record_already_archived_spec(
                _spec_context_for_archived(
                    repository, resolved_feature_path, exc.source_pr
                ),
                str(exc),
                token,
                actor=actor,
            )
            return
        preflight = run_spec_preflight(
            spec,
            skip_if_pr_exists=skip_if_pr_exists,
            token=token,
        )
        if preflight.skip:
            _record_spec_skip(
                spec,
                preflight.reason,
                token,
                existing_pr_url=preflight.existing_pr_url,
                actor=actor,
            )
            return
        _run_spec_mode(spec=spec, token=token, actor=actor)
        return

    _run_issue_mode(
        token=token,
        repository=repository,
        issue_number_raw=_get_env("ISSUE_NUMBER"),
        actor=actor,
        skip_if_pr_exists=skip_if_pr_exists,
    )


if __name__ == "__main__":
    main()
