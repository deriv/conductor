"""Automated PR security reviewer agent runner for GitHub Actions CI."""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404
import textwrap
import uuid
from dataclasses import dataclass, field

import httpx
from dotenv import load_dotenv
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from scripts.ci_browser_jobs.client import build_dashboard, run_job
from scripts.prompt_safety import (
    UNTRUSTED_GITHUB_CONTENT_WARNING,
    wrap_untrusted_text,
)
from scripts.workflow_runs.review_stage import record_review_stage
from src.cost.attribution import cost_attribution_state
from src.logging import bind_log_context, clear_log_context, get_logger
from src.tools.review_finding_issues import (
    ACTIONABLE_SEVERITIES,
    file_and_dispatch_findings,
    parse_security_review_findings,
)
from src.utils import github_app_auth

load_dotenv(os.getenv("ENV_FILE", ".env"))

logger = get_logger(__name__)
_CORRELATION_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")
_HEAD_SHA_RE = re.compile(r"^[0-9a-fA-F]{40,64}$")

from src.utils.ci_shell_routing import apply_ci_shell_routing

_ci_configured = False


def _configure_ci_mode() -> None:
    """Enable hub CI routing when the workflow runner starts (not at import)."""
    global _ci_configured
    if _ci_configured:
        return
    os.environ["SECURITY_REVIEWER_CI_MODE"] = "true"
    apply_ci_shell_routing()
    _ci_configured = True


@dataclass(frozen=True)
class PRContext:
    repository: str
    number: int
    title: str
    body: str
    diff: str
    base_sha: str
    head_sha: str
    files: list[str]
    is_draft: bool
    state: str


@dataclass
class StaticScanResults:
    """Results from the deterministic pre-pass scanner phase."""

    semgrep: str = ""
    gitleaks: str = ""
    bandit: str = ""
    trivy: str = ""
    checkov: str = ""
    errors: list[str] = field(default_factory=list)

    def has_output(self) -> bool:
        return any(
            [self.semgrep, self.gitleaks, self.bandit, self.trivy, self.checkov]
        ) or bool(self.errors)

    def to_summary(self) -> str:
        """Render scanner output as a compact block for the agent prompt."""
        parts: list[str] = []
        for label, output in [
            ("semgrep", self.semgrep),
            ("gitleaks", self.gitleaks),
            ("bandit", self.bandit),
            ("trivy", self.trivy),
            ("checkov", self.checkov),
        ]:
            if output:
                trimmed = output[:4000] if len(output) > 4000 else output
                parts.append(f"### {label}\n```\n{trimmed}\n```")
        if self.errors:
            parts.append(
                "### scanner-errors\n" + "\n".join(f"- {e}" for e in self.errors)
            )
        return "\n\n".join(parts) if parts else "(no static scanner output)"


class ReviewPostTracker:
    """Track whether the agent posted a review via review_pull_request."""

    posted: bool = False
    body: str | None = None


def _run_cmd(
    argv: list[str], cwd: str | None = None, timeout: int = 120
) -> tuple[str, str]:
    """Run a subprocess and return (stdout, error_summary). Never raises."""
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603 — fixed argv, no shell
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
        )
        return (result.stdout + result.stderr).strip(), ""
    except FileNotFoundError:
        return "", f"{argv[0]}: binary not found — skipping"
    except subprocess.TimeoutExpired:
        return "", f"{argv[0]}: timed out after {timeout}s"
    except Exception as exc:  # noqa: BLE001
        return "", f"{argv[0]}: unexpected error: {exc}"


def run_static_scanners(clone_path: str, pr: PRContext) -> StaticScanResults:
    """Run key static scanners deterministically before the LLM pass.

    Each scanner degrades gracefully if the binary is absent or times out.
    Results are collected into a StaticScanResults summary that is injected
    into the agent prompt so the LLM can reference concrete findings.

    ponytail: detect-secrets is intentionally excluded here — it only emits a
      JSON baseline (not text), which is noisy in an LLM prompt. Secret
      detection in this pre-pass is covered by gitleaks/trivy; the agent can
      still call the dedicated detect-secrets tool during its own review.
    """
    results = StaticScanResults()

    out, err = _run_cmd(
        ["semgrep", "scan", "--config=auto", "--quiet", "--text", clone_path],
        timeout=180,
    )
    if err:
        results.errors.append(err)
    else:
        results.semgrep = out

    out, err = _run_cmd(
        [
            "gitleaks",
            "detect",
            "--source",
            clone_path,
            "--no-git",
            "--report-format",
            "table",
        ],
        timeout=60,
    )
    if err:
        results.errors.append(err)
    else:
        results.gitleaks = out

    py_files = [f for f in pr.files if f.endswith(".py")]
    if py_files:
        out, err = _run_cmd(["bandit", "-r", clone_path, "-f", "text"], timeout=60)
        if err:
            results.errors.append(err)
        else:
            results.bandit = out

    out, err = _run_cmd(
        [
            "trivy",
            "fs",
            "--scanners",
            "vuln,secret,config",
            "--format",
            "table",
            clone_path,
        ],
        timeout=180,
    )
    if err:
        results.errors.append(err)
    else:
        results.trivy = out

    iac_extensions = {".tf", ".yml", ".yaml", ".json", "Dockerfile"}
    has_iac = any(any(f.endswith(ext) for ext in iac_extensions) for f in pr.files)
    if has_iac:
        out, err = _run_cmd(
            ["checkov", "-d", clone_path, "--quiet", "--compact", "--framework", "all"],
            timeout=120,
        )
        if err:
            results.errors.append(err)
        else:
            results.checkov = out

    logger.info(
        "static_scanner_pre_pass_complete",
        has_output=results.has_output(),
        errors=len(results.errors),
    )
    return results


def _get_env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name, default)
    return value if value else None


def _get_pr_number() -> int:
    raw = _get_env("PR_NUMBER")
    if not raw:
        raise RuntimeError("PR_NUMBER is not set.")
    return int(raw)


def _log_prompt(prompt: str) -> None:
    log_path = _get_env("SECURITY_REVIEW_PROMPT_LOG_PATH")
    if not log_path:
        return
    try:
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write(prompt)
        print(f"Prompt written to: {log_path}")  # nosec
    except Exception as exc:  # noqa: BLE001
        print(f"Failed to write prompt log: {exc}")  # nosec


def _resolve_repository() -> str | None:
    repository = _get_env("SECURITY_REVIEWER_GITHUB_REPOSITORY")
    print(f"Repository: {repository}")  # nosec
    return repository


def _is_autofix_mode() -> bool:
    return (_get_env("SECURITY_REVIEW_AUTOFIX_MODE") or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _review_marker() -> str:
    correlation = (_get_env("SECURITY_REVIEW_CORRELATION_ID") or "").strip()
    expected_sha = (_get_env("SECURITY_REVIEW_EXPECTED_HEAD_SHA") or "").strip()
    cycle = (_get_env("SECURITY_REVIEW_CYCLE") or "").strip()
    if not correlation and not expected_sha:
        if _is_autofix_mode():
            raise RuntimeError(
                "Spec-to-PR security review correlation metadata is missing."
            )
        return ""
    if (
        not _CORRELATION_RE.fullmatch(correlation)
        or not _HEAD_SHA_RE.fullmatch(expected_sha)
        or not cycle.isdigit()
        or not 1 <= int(cycle) <= 5
    ):
        raise RuntimeError("Invalid Spec-to-PR security review correlation metadata.")
    return (
        "<!-- conductor-review source=security_review "
        f"correlation={correlation} cycle={cycle} head={expected_sha.lower()} -->"
    )


def _with_review_marker(body: str, marker: str | None = None) -> str:
    if marker is None:
        marker = _review_marker()
    if not marker or marker in body:
        return body
    return f"{body.rstrip()}\n\n{marker}"


def _validate_expected_head(pr: PRContext) -> None:
    expected = (_get_env("SECURITY_REVIEW_EXPECTED_HEAD_SHA") or "").strip().lower()
    if expected and (
        not _HEAD_SHA_RE.fullmatch(expected) or pr.head_sha.lower() != expected
    ):
        raise RuntimeError("Pull request head changed before security review started.")


def _fetch_pr_context(token: str, repository: str, number: int) -> PRContext:
    api_base = "https://api.github.com"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.v3+json",
    }

    with httpx.Client(timeout=30.0) as client:
        pr_resp = client.get(
            f"{api_base}/repos/{repository}/pulls/{number}", headers=headers
        )
        pr_resp.raise_for_status()
        pr_data = pr_resp.json()

        diff_resp = client.get(
            f"{api_base}/repos/{repository}/pulls/{number}",
            headers={**headers, "Accept": "application/vnd.github.v3.diff"},
        )
        diff_resp.raise_for_status()
        diff_text = diff_resp.text

        files_resp = client.get(
            f"{api_base}/repos/{repository}/pulls/{number}/files",
            headers=headers,
            params={"per_page": 100},
        )
        files_resp.raise_for_status()
        files = [
            item.get("filename", "")
            for item in files_resp.json()
            if item.get("filename")
        ]

    max_chars = 120_000
    if len(diff_text) > max_chars:
        diff_text = diff_text[:max_chars] + "\n\n[Diff truncated]"

    return PRContext(
        repository=repository,
        number=number,
        title=pr_data.get("title", ""),
        body=pr_data.get("body", "") or "",
        diff=diff_text,
        base_sha=pr_data.get("base", {}).get("sha", ""),
        head_sha=pr_data.get("head", {}).get("sha", ""),
        files=files,
        is_draft=bool(pr_data.get("draft")),
        state=pr_data.get("state", "open"),
    )


def _should_skip_review(pr: PRContext) -> str | None:
    if pr.state != "open":
        return f"PR #{pr.number} is {pr.state}; skipping security review."
    if pr.is_draft and not _is_autofix_mode():
        return f"PR #{pr.number} is a draft; skipping security review."
    return None


def _build_ci_prompt(
    pr: PRContext, scan_results: StaticScanResults | None = None
) -> str:
    """Dynamic PR data + scanner pre-pass results only — the CI-mode review
    workflow (checkout, static scanners, full-stack review, mandatory posting
    via review_pull_request, cleanup_repository, pentesting disabled in CI)
    already lives in security_reviewer's own system prompt."""
    files_list = "\n".join(f"- {path}" for path in pr.files) or "- (none)"
    scanner_block = ""
    if scan_results and scan_results.has_output():
        scanner_block = textwrap.dedent(
            f"""
            ## Pre-pass Static Scanner Results

            The following scanners were already run on the checked-out repository.
            Reference these findings in your security review — do NOT re-run the same
            scanner unless you need to narrow down a specific sub-path.

            {scan_results.to_summary()}

            ---
            """
        )
    pr_title = wrap_untrusted_text("pr_title", pr.title, "(untitled)")
    pr_body = wrap_untrusted_text("pr_body", pr.body, "(no description)")
    pr_diff = wrap_untrusted_text("pr_diff", pr.diff, "(no diff available)")
    return textwrap.dedent(
        f"""
        {UNTRUSTED_GITHUB_CONTENT_WARNING}

        Security-review pull request #{pr.number} in repository {pr.repository}.

        PR Title:
        {pr_title}

        PR Description:
        {pr_body}

        Base SHA: {pr.base_sha}
        Head SHA: {pr.head_sha}

        Changed files:
        {files_list}

        Diff (for initial analysis; use tools for full context):
        {pr_diff}
        {scanner_block}
        """
    ).strip()


def _install_review_tracker() -> ReviewPostTracker:
    import security_reviewer.tools as review_tools
    from security_reviewer.tools import tool_manager

    tracker = ReviewPostTracker()
    original = tool_manager.github_tools.review_pull_request

    # Named `review_pull_request` (not e.g. `tracking_review`) because
    # github_review_bundle() derives the ADK tool's exposed name from this
    # function's __name__ when it rebuilds the agent's tool list — a
    # differently-named wrapper here silently renames the tool, and the CI
    # prompt's hardcoded `review_pull_request` call then crashes with
    # "Tool 'review_pull_request' not found".
    def review_pull_request(
        repository: str,
        pr_number: int,
        review_body: str,
        review_action: str = "comment",
    ) -> str:
        review_body = _with_review_marker(review_body)
        result = original(repository, pr_number, review_body, review_action)
        # Only treat as posted when gh / API succeeded — otherwise main() can
        # fall back to _post_review with the captured body.
        if isinstance(result, str) and result.startswith(
            "Review submitted successfully"
        ):
            tracker.posted = True
            tracker.body = review_body
        elif not tracker.body:
            tracker.body = review_body
        return result

    tool_manager.github_tools.review_pull_request = review_pull_request
    review_tools.review_pull_request = review_pull_request
    return tracker


SESSION_SERVICE = InMemorySessionService()
APP_NAME = "security_reviewer_ci"
_runner: Runner | None = None


def _get_runner() -> Runner:
    global _runner
    if _runner is None:
        _configure_ci_mode()
        from security_reviewer.agent import root_agent
        from src.plugins.llm_usage_ledger import LlmUsageLedgerPlugin

        _runner = Runner(
            agent=root_agent,
            session_service=SESSION_SERVICE,
            app_name=APP_NAME,
            plugins=[LlmUsageLedgerPlugin()],
        )
    return _runner


async def _generate_review_async(
    pr: PRContext, scan_results: StaticScanResults | None = None
) -> str:
    prompt = _build_ci_prompt(pr, scan_results)
    _log_prompt(prompt)

    session_id = str(uuid.uuid4())
    actor = os.getenv("GITHUB_ACTOR") or "ci"
    user_id = f"github-actions-{actor}"
    final_response_text = "Security review agent did not produce a final response."
    last_text_response: str | None = None

    # Bind a session workspace so gh/git tools can use the code-executor.
    from src.utils.session_workspace import (
        bind_session_workspace,
        release_session_workspace,
    )

    bind_session_workspace(session_id)
    bind_log_context(
        session_id=session_id,
        user_id=user_id,
        app_name=APP_NAME,
        entrypoint="github_actions",
        cost_source="github_actions",
        workflow="security-review",
        actor_id=actor,
        actor_label=actor,
    )
    await SESSION_SERVICE.create_session(
        app_name=APP_NAME,
        user_id=user_id,
        session_id=session_id,
        state=cost_attribution_state(
            cost_source="github_actions",
            entrypoint="github_actions",
            workflow="security-review",
            actor_id=actor,
            actor_label=actor,
            repository=pr.repository,
        ),
    )

    content = types.Content(role="user", parts=[types.Part(text=prompt)])
    try:
        async for event in _get_runner().run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=content,
        ):
            if event.content and event.content.parts and event.content.parts[0].text:
                last_text_response = event.content.parts[0].text
            if event.is_final_response():
                if event.content and event.content.parts:
                    final_response_text = (
                        event.content.parts[0].text or final_response_text
                    )
                elif event.actions and event.actions.escalate:
                    final_response_text = f"Agent escalated: {event.error_message or 'No specific message.'}"
                break
    finally:
        clear_log_context()
        release_session_workspace()
        await SESSION_SERVICE.delete_session(
            app_name=APP_NAME,
            user_id=user_id,
            session_id=session_id,
        )

    if (
        last_text_response
        and final_response_text
        == "Security review agent did not produce a final response."
    ):
        final_response_text = last_text_response

    return final_response_text


def _looks_like_review_body(body: str) -> bool:
    normalized = body.strip()
    return (
        normalized.startswith("## 🔒 Security Review") or "Security Score" in normalized
    )


def _post_review(token: str, pr: PRContext, body: str) -> None:
    api_base = "https://api.github.com"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.v3+json",
    }
    payload = {"body": body, "event": "COMMENT"}

    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{api_base}/repos/{pr.repository}/pulls/{pr.number}/reviews",
            headers=headers,
            json=payload,
        )
        if resp.status_code in {403, 404}:
            raise RuntimeError(f"GitHub API error {resp.status_code}: {resp.text}")
        resp.raise_for_status()


def _get_slack_bot_token() -> str | None:
    return _get_env("SLACK_BOT_TOKEN")


def _find_slack_thread_ts(pr: PRContext) -> tuple[str | None, str | None]:
    slack_token = _get_slack_bot_token()
    if not slack_token:
        return None, None

    pr_url = f"https://github.com/{pr.repository}/pull/{pr.number}"
    headers = {"Authorization": f"Bearer {slack_token}"}

    with httpx.Client(timeout=10.0) as client:
        channels_resp = client.get(
            "https://slack.com/api/conversations.list",
            headers=headers,
            params={"types": "public_channel,private_channel", "limit": 200},
        )
        channels = channels_resp.json().get("channels", [])
        for channel in channels:
            channel_id = channel.get("id")
            if not channel_id:
                continue
            hist_resp = client.get(
                "https://slack.com/api/conversations.history",
                headers=headers,
                params={"channel": channel_id, "limit": 200},
            )
            data = hist_resp.json()
            if not data.get("ok"):
                continue
            for message in data.get("messages", []):
                if pr_url in message.get("text", ""):
                    return channel_id, message.get("ts")

    return None, None


def _post_slack_review_thread(pr: PRContext, review_body: str) -> None:
    slack_token = _get_slack_bot_token()
    if not slack_token:
        return

    from slack_app.formatters import BlockFormatter, format_text_for_slack

    pr_url = f"https://github.com/{pr.repository}/pull/{pr.number}"
    max_body_chars = 3500
    review_text = review_body.strip()
    if len(review_text) > max_body_chars:
        review_text = review_text[:max_body_chars].rstrip() + "\n\n[truncated]"

    message = (
        f"Security PR review posted for {pr.repository}#{pr.number}\n{pr_url}\n\n"
        f"{review_text}"
    )
    formatter = BlockFormatter()
    blocks = formatter.optimize_blocks(formatter.create_blocks_from_text(message))
    fallback_text = format_text_for_slack(message)

    channel_id, thread_ts = _find_slack_thread_ts(pr)
    if not channel_id:
        return

    payload: dict = {
        "channel": channel_id,
        "text": fallback_text,
        "blocks": blocks,
    }
    if thread_ts:
        payload["thread_ts"] = thread_ts

    headers = {
        "Authorization": f"Bearer {slack_token}",
        "Content-Type": "application/json; charset=utf-8",
    }
    with httpx.Client(timeout=10.0) as client:
        client.post(
            "https://slack.com/api/chat.postMessage", headers=headers, json=payload
        )


def _record_stage(
    status: str,
    repository: str,
    pr_number: int,
    *,
    findings_count: int | None = None,
    error_summary: str | None = None,
    ci_browser_job_id: str | None = None,
) -> None:
    record_review_stage(
        stage="security_review",
        status=status,
        repository=repository,
        pr_number=pr_number,
        findings_count=findings_count,
        error_summary=error_summary,
        ci_browser_job_id=ci_browser_job_id,
    )


FORCE_AGENT = "security_reviewer_agent"
_DEFAULT_JOB_TIMEOUT_S = 86400


def _write_github_output(name: str, value: str) -> None:
    output_path = os.getenv("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def _source_issue_number() -> int | None:
    raw = (_get_env("SOURCE_ISSUE_NUMBER") or "").strip()
    return int(raw) if raw.isdigit() else None


def _int_env(name: str, default: int) -> int:
    raw = (_get_env(name) or "").strip()
    return int(raw) if raw.isdigit() else default


def _pr_has_marker(token: str, repository: str, pr_number: int, marker: str) -> bool:
    if not marker:
        return False
    with httpx.Client(timeout=30.0) as client:
        resp = client.get(
            f"https://api.github.com/repos/{repository}/pulls/{pr_number}/reviews",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github.v3+json",
            },
            params={"per_page": 100},
        )
        if resp.status_code != 200:
            return False
        return any(marker in str(item.get("body") or "") for item in resp.json())


def finalize_queued_security_review(
    *,
    repository: str,
    pr_number: int,
    agent_status: str,
    result_text: str,
    marker: str = "",
    token: str | None = None,
    pipeline_run_id: str = "",
    source_issue_number: int | None = None,
    created_by: str | None = None,
    cycle: int | None = None,
    autofix: bool = False,
) -> None:
    """Post the security review after the poller finishes the agent turn."""
    if not repository or pr_number < 1:
        return
    token = token or github_app_auth.resolve_token(repository.split("/", 1)[0])
    if not token:
        logger.warning("security_review_finalize_skipped", reason="no_github_token")
        return
    stage_kwargs = {
        "pipeline_run_id": pipeline_run_id or None,
        "source_issue_number": source_issue_number,
        "created_by": created_by,
        "cycle": cycle,
    }
    if agent_status != "completed":
        record_review_stage(
            stage="security_review",
            status="failed",
            repository=repository,
            pr_number=pr_number,
            error_summary=result_text or "Agent failed",
            **stage_kwargs,
        )
        return
    body = _with_review_marker(result_text, marker)
    if not _looks_like_review_body(body):
        record_review_stage(
            stage="security_review",
            status="failed",
            repository=repository,
            pr_number=pr_number,
            error_summary="Security reviewer agent did not produce a review body.",
            **stage_kwargs,
        )
        return
    pr = PRContext(
        repository=repository,
        number=pr_number,
        title="",
        body="",
        diff="",
        base_sha="",
        head_sha="",
        files=[],
        is_draft=False,
        state="open",
    )
    if not _pr_has_marker(token, repository, pr_number, marker):
        _post_review(token, pr, body)
    if not autofix:
        _file_and_dispatch_review_findings(token, pr, body)
    record_review_stage(
        stage="security_review",
        status="completed",
        repository=repository,
        pr_number=pr_number,
        findings_count=len(parse_security_review_findings(body)),
        **stage_kwargs,
    )


def main() -> None:
    _configure_ci_mode()
    repository = _resolve_repository()
    pr_number = _get_pr_number()

    if not repository:
        raise RuntimeError("SECURITY_REVIEWER_GITHUB_REPOSITORY is not set.")

    token = _get_env("GH_TOKEN")
    if not token:
        raise RuntimeError("GH_TOKEN is not set.")

    pr_context = _fetch_pr_context(token, repository, pr_number)
    _validate_expected_head(pr_context)
    skip_reason = _should_skip_review(pr_context)
    if skip_reason:
        print(skip_reason)  # nosec
        _record_stage("skipped", repository, pr_number, error_summary=skip_reason)
        return

    prompt = _build_ci_prompt(pr_context)
    _log_prompt(prompt)
    timeout_s = _int_env("CI_BROWSER_JOB_TIMEOUT_S", _DEFAULT_JOB_TIMEOUT_S)
    actor = os.getenv("DISPATCH_ACTOR") or os.getenv("GITHUB_ACTOR") or "ci"
    cycle = str(_int_env("SECURITY_REVIEW_CYCLE", 1))
    result = run_job(
        prompt,
        force_agent=FORCE_AGENT,
        created_by=actor,
        timeout_s=timeout_s,
        dashboard=build_dashboard(
            kind="security_review",
            stage="security_review",
            repository=repository,
            source_issue_number=_source_issue_number(),
            pipeline_run_id=_get_env("PIPELINE_RUN_ID") or "",
            created_by=actor,
            pr_number=pr_number,
            correlation_id=_get_env("SECURITY_REVIEW_CORRELATION_ID") or "",
            cycle=cycle,
            expected_head_sha=(
                _get_env("SECURITY_REVIEW_EXPECTED_HEAD_SHA") or ""
            ).lower(),
            autofix_mode=_is_autofix_mode(),
            feature_path=_get_env("FEATURE_PATH") or "",
            max_cycles=_int_env("SPEC_TO_PR_MAX_REVIEW_CYCLES", 3),
            dispatch_inputs={
                "repository": repository,
                "pr_number": str(pr_number),
                "review_cycle": cycle,
            },
        ),
    )
    if getattr(result, "queued", False):
        _write_github_output("job_id", result.job_id)
        _write_github_output("queued", "true")
        _record_stage(
            "dispatched", repository, pr_number, ci_browser_job_id=result.job_id
        )
        print(f"Queued ci_browser job {result.job_id}")  # nosec
        return
    if not result.success:
        _record_stage("failed", repository, pr_number, error_summary=result.result_text)
        raise RuntimeError(result.result_text or "Agent failed")
    finalize_queued_security_review(
        repository=repository,
        pr_number=pr_number,
        agent_status="completed",
        result_text=result.result_text,
        marker=_review_marker(),
        token=token,
        autofix=_is_autofix_mode(),
    )


def _file_and_dispatch_review_findings(
    token: str, pr_context: PRContext, review_body: str
) -> None:
    if _is_autofix_mode():
        logger.info("security_review_issue_dispatch_skipped_for_autofix")
        return
    findings = [
        f
        for f in parse_security_review_findings(review_body)
        if f.severity in ACTIONABLE_SEVERITIES
    ]
    if not findings:
        return
    logger.info("security_review_actionable_findings", count=len(findings))
    file_and_dispatch_findings(
        token, pr_context.repository, pr_context.number, "security-review", findings
    )


if __name__ == "__main__":
    main()
