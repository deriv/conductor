"""Shared GitHub Actions workflow_dispatch tools for agent packages.

Parameterized by agent label and allowed-repository setting so multiple agents
can trigger workflows in different repo allowlists without duplicating the
GitHub REST client logic.
"""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass
from http import HTTPStatus

import httpx
import yaml

from src.config.settings import settings
from src.logging import get_logger
from src.tools.authz import require_access
from src.utils import github_app_auth

logger = get_logger(__name__)

_GITHUB_API = "https://api.github.com"

# Transient HTTP statuses (rate limits + GitHub 5xx) that should be retried while
# polling a run, so a single blip never aborts the full wait window early.
_RETRYABLE_RUN_STATUS_CODES = frozenset(
    {
        HTTPStatus.FORBIDDEN,  # secondary rate limit
        HTTPStatus.TOO_MANY_REQUESTS,
        HTTPStatus.INTERNAL_SERVER_ERROR,
        HTTPStatus.BAD_GATEWAY,
        HTTPStatus.SERVICE_UNAVAILABLE,
        HTTPStatus.GATEWAY_TIMEOUT,
    }
)

_STRIP_TS = re.compile(r"^\ufeff?\d{4}-\d{2}-\d{2}T[\d:.]+Z ")
_STRIP_ANSI = re.compile(r"\x1b\[[0-9;]*[mGKHFABCDJK]")
_SECRET_PATTERNS = re.compile(
    r"((?:ghp|ghs|gho|github_pat|token|password|secret|api[-_]?key|Bearer)\s*[=:]\s*)\S+",
    re.IGNORECASE,
)
_NOISE = re.compile(
    r"^(##\[|::set-output|::add-mask|::debug|::group|::endgroup"
    r"|\[command\]|shell:|env:|Evaluate and set job outputs"
    r"|Post job cleanup|Set up job|Complete job"
    r"|Cache hit occurred|Temporarily overriding HOME"
    r"|Adding repository directory|Removing SSH|Removing HTTP"
    r"|Removing credentials|Removing includeIf"
    r"|npm warn |npm notice |yarn info |yarn warn "
    r"|Downloading |Installing collected|Collecting |Requirement already"
    r")",
    re.IGNORECASE,
)


def truncate_job_log_for_llm(text: str, max_chars: int) -> str:
    """Prefer the end of a job log where test runners usually print summaries."""
    if max_chars < 1:
        return ""
    if len(text) <= max_chars:
        return text

    omitted = max(0, len(text) - max_chars)
    for _ in range(5):
        notice = (
            f"(... {omitted} characters omitted from the start of this job's log; "
            "showing the end where pass/fail summaries usually appear.)\n"
        )
        budget = max_chars - len(notice)
        if budget < 1:
            return text[-max_chars:]
        new_omitted = len(text) - budget
        if new_omitted == omitted:
            return notice + text[-budget:]
        omitted = new_omitted

    return text[-max_chars:]


def _coerce_workflow_inputs(inputs: object) -> dict | None | str:
    """Normalize workflow_dispatch inputs to a dict.

    Some models stringify nested objects in tool calls, so ``{"suite": "full"}``
    arrives as a JSON string. GitHub's dispatch API 422s unless ``inputs`` is an
    object. Returns an ``Error: ...`` string when the value cannot be an object.
    """
    if inputs is None:
        return None
    if isinstance(inputs, str):
        text = inputs.strip()
        if not text:
            return None
        try:
            inputs = json.loads(text)
        except json.JSONDecodeError:
            return (
                "Error: inputs must be a JSON object of workflow input names to values."
            )
    if not isinstance(inputs, dict):
        return "Error: inputs must be a JSON object of workflow input names to values."
    return inputs


@dataclass
class GitHubActionsToolkit:
    """GitHub Actions tools bound to one agent's repository allowlist."""

    agent_label: str
    allowed_repo_setting: str

    def allowed_repos(self) -> list[str]:
        raw = getattr(settings, self.allowed_repo_setting, "")
        return [r.strip().lower() for r in str(raw).split(",") if r.strip()]

    def validate_repo(self, repo: str) -> str | None:
        requested_repo = repo.strip().lower()
        allowed = self.allowed_repos()
        if requested_repo in allowed:
            return None

        logger.warning(
            "Blocked %s GitHub tool call for repo '%s'; allowed repos are '%s'",
            self.agent_label,
            repo,
            allowed,
        )
        return (
            f"Error: This {self.agent_label} GitHub tool is restricted to "
            f"the following repositories: {', '.join(f'`{r}`' for r in allowed)}. "
            f"Requested repo: `{repo}`."
        )

    def _headers(self, repo: str) -> dict[str, str]:
        """Build auth headers using a per-org GitHub App installation token."""
        org = repo.split("/", 1)[0] if "/" in repo else ""
        token = github_app_auth.resolve_token(org)
        if not token:
            raise ValueError(
                "No GitHub credentials available: configure the GitHub App "
                "(GITHUB_APP_ID/GITHUB_APP_PRIVATE_KEY)."
            )
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def get_repository_default_branch(self, repo: str) -> str:
        """Return the repository default branch from the GitHub API."""
        repo_error = self.validate_repo(repo)
        if repo_error:
            return repo_error

        url = f"{_GITHUB_API}/repos/{repo}"
        with httpx.Client() as client:
            try:
                response = client.get(url, headers=self._headers(repo), timeout=30)
            except httpx.RequestError as e:
                logger.error(
                    "network_error_fetching_default_branch", repo=repo, error=e
                )
                return f"Error: Network error fetching default branch for {repo}: {e}"

            if response.status_code != HTTPStatus.OK:
                logger.error(
                    "failed_to_fetch_default_branch",
                    repo=repo,
                    status=response.status_code,
                    body=response.text[:500],
                )
                return (
                    f"Error: GitHub API returned {response.status_code} when fetching "
                    f"default branch for {repo}. Check server logs for details."
                )

            default_branch = response.json().get("default_branch")
            if not default_branch:
                return f"Error: Repository {repo} has no default_branch in the GitHub API response."

            logger.info(
                "resolved_repository_default_branch", repo=repo, ref=default_branch
            )
            return str(default_branch)

    @require_access(level="write")
    def trigger_github_workflow(
        self,
        repo: str,
        workflow_id: str,
        ref: str | None = None,
        inputs: dict | None = None,
    ) -> str:
        """Trigger a GitHub Actions workflow_dispatch workflow and return the run ID.

        When *ref* is omitted, uses the repository default branch from the GitHub API.
        """
        repo_error = self.validate_repo(repo)
        if repo_error:
            return repo_error

        inputs = _coerce_workflow_inputs(inputs)
        if isinstance(inputs, str):
            return inputs

        if not (ref and ref.strip()):
            ref = self.get_repository_default_branch(repo)
            if ref.startswith("Error:"):
                return ref

        ref = ref.strip()
        logger.info(
            "triggering_workflow_on", workflow_id=workflow_id, repo=repo, ref=ref
        )

        url = f"{_GITHUB_API}/repos/{repo}/actions/workflows/{workflow_id}/dispatches"
        payload: dict = {"ref": ref, "return_run_details": True}
        if inputs:
            payload["inputs"] = inputs

        with httpx.Client() as client:
            try:
                response = client.post(
                    url, headers=self._headers(repo), json=payload, timeout=30
                )
            except httpx.RequestError as e:
                logger.error("network_error_triggering_workflow", error=e)
                return f"Error: Network error triggering workflow: {e}"

            if response.status_code not in (200, 204):
                logger.error(
                    "Failed to trigger workflow '%s' on %s: HTTP %s — %s",
                    workflow_id,
                    repo,
                    response.status_code,
                    response.text[:500],
                )
                return (
                    f"Error: GitHub API returned {response.status_code} when triggering "
                    f"'{workflow_id}' on {repo}. Check server logs for details."
                )

            try:
                body = response.json() if response.content else {}
            except ValueError:
                logger.error(
                    "dispatch_succeeded_but_response_body_was_not_json",
                    text=response.text[:200],
                )
                body = {}
            raw_id = body.get("workflow_run_id")
            run_id = str(raw_id) if raw_id is not None else ""
            run_url = body.get("html_url") or body.get("run_url") or ""

            if not run_id:
                logger.error(
                    "dispatch_succeeded_but_response_contained_no_run_id", body=body
                )
                actions_url = (
                    f"https://github.com/{repo}/actions/workflows/{workflow_id}"
                    if not workflow_id.isdigit()
                    else f"https://github.com/{repo}/actions"
                )
                return (
                    "Error: Workflow was triggered but the response did not include a run ID. "
                    f"Check the Actions tab manually: {actions_url}"
                )

            logger.info("workflow_triggered_run_id", run_id=run_id, run_url=run_url)
            return json.dumps({"run_id": run_id, "url": run_url})

    def wait_for_workflow_completion(
        self,
        repo: str,
        run_id: str,
    ) -> str:
        """Block until a GitHub Actions workflow run completes and return the final status.

        Poll interval and timeout come from settings (`RELEASE_AUTOMATION_WORKFLOW_WAIT_*`),
        not tool parameters, so an agent can't shorten the wait window on a call-by-call basis.
        """
        repo_error = self.validate_repo(repo)
        if repo_error:
            return repo_error

        poll_interval = settings.RELEASE_AUTOMATION_WORKFLOW_WAIT_POLL_INTERVAL_SECONDS
        timeout_minutes = settings.RELEASE_AUTOMATION_WORKFLOW_WAIT_TIMEOUT_MINUTES
        url = f"{_GITHUB_API}/repos/{repo}/actions/runs/{run_id}"
        max_attempts = (timeout_minutes * 60) // poll_interval
        logger.info(
            f"Waiting for run {run_id} on {repo} "
            f"(poll every {poll_interval}s, timeout {timeout_minutes}m)"
        )

        with httpx.Client() as client:
            for attempt in range(1, max_attempts + 1):
                try:
                    response = client.get(url, headers=self._headers(repo), timeout=30)
                    response.raise_for_status()
                except httpx.HTTPStatusError as e:
                    if e.response.status_code in _RETRYABLE_RUN_STATUS_CODES:
                        logger.warning(
                            "status_check_transient_error_retrying",
                            attempt=attempt,
                            status=e.response.status_code,
                            error=e,
                        )
                        time.sleep(poll_interval)
                        continue
                    logger.error(
                        "status_check_failed_attempt", attempt=attempt, error=e
                    )
                    return f"Error: Could not fetch run status for run {run_id}: {e}"
                except httpx.RequestError as e:
                    logger.warning(
                        "network_error_on_attempt_retrying", attempt=attempt, error=e
                    )
                    time.sleep(poll_interval)
                    continue

                data = response.json()
                status = data.get("status", "")
                conclusion = data.get("conclusion")

                logger.debug(
                    "run_attempt",
                    run_id=run_id,
                    attempt=attempt,
                    max_attempts=max_attempts,
                    status=status,
                    conclusion=conclusion,
                )

                if status == "completed":
                    return json.dumps(
                        {
                            "run_id": run_id,
                            "status": status,
                            "conclusion": conclusion,
                            "name": data.get("name"),
                            "url": data.get("html_url"),
                            "created_at": data.get("created_at"),
                            "updated_at": data.get("updated_at"),
                        }
                    )

                time.sleep(poll_interval)

        return (
            f"Error: Run {run_id} did not complete within {timeout_minutes} minutes. "
            f"Check the run directly: https://github.com/{repo}/actions/runs/{run_id}"
        )

    def list_newer_workflow_runs(self, repo: str, run_id: str) -> str:
        """List same-workflow same-branch runs created after the tracked run.

        Does not pick a successor — the agent chooses which candidate (if any)
        debounced the tracked run from the returned ``newer_runs`` list.
        """
        repo_error = self.validate_repo(repo)
        if repo_error:
            return repo_error

        tracked_id = str(run_id).strip()
        if not tracked_id:
            return "Error: run_id is required."

        run_url = f"{_GITHUB_API}/repos/{repo}/actions/runs/{tracked_id}"
        with httpx.Client() as client:
            try:
                run_response = client.get(
                    run_url, headers=self._headers(repo), timeout=30
                )
                run_response.raise_for_status()
            except (httpx.HTTPStatusError, httpx.RequestError) as e:
                logger.error(
                    "failed_to_fetch_tracked_run_for_newer_list",
                    run_id=tracked_id,
                    repo=repo,
                    error=e,
                )
                return f"Error: Could not fetch workflow run {tracked_id}: {e}"

            tracked = run_response.json()
            workflow_id = tracked.get("workflow_id")
            head_branch = tracked.get("head_branch") or ""
            created_at = tracked.get("created_at") or ""
            event = tracked.get("event") or ""
            if not workflow_id or not head_branch or not created_at:
                return (
                    "Error: Tracked run is missing workflow_id, head_branch, or "
                    f"created_at needed to list newer runs: {tracked_id}"
                )

            list_url = (
                f"{_GITHUB_API}/repos/{repo}/actions/workflows/{workflow_id}/runs"
            )
            params: dict[str, str | int] = {
                "branch": head_branch,
                "per_page": settings.RELEASE_AUTOMATION_GITHUB_JOBS_PER_PAGE,
            }

            try:
                list_response = client.get(
                    list_url,
                    headers=self._headers(repo),
                    params=params,
                    timeout=30,
                )
                list_response.raise_for_status()
            except (httpx.HTTPStatusError, httpx.RequestError) as e:
                logger.error(
                    "failed_to_list_newer_workflow_runs",
                    run_id=tracked_id,
                    workflow_id=workflow_id,
                    branch=head_branch,
                    error=e,
                )
                return (
                    f"Error: Could not list runs for workflow {workflow_id} "
                    f"on branch {head_branch}: {e}"
                )

            runs = list_response.json().get("workflow_runs") or []
            newer_runs: list[dict] = []
            for run in runs:
                candidate_id = str(run.get("id", ""))
                candidate_created = run.get("created_at") or ""
                if not candidate_id or candidate_id == tracked_id:
                    continue
                if candidate_created <= created_at:
                    continue
                newer_runs.append(
                    {
                        "run_id": candidate_id,
                        "status": run.get("status"),
                        "conclusion": run.get("conclusion"),
                        "created_at": candidate_created,
                        "url": run.get("html_url")
                        or f"https://github.com/{repo}/actions/runs/{candidate_id}",
                        "event": run.get("event"),
                        "name": run.get("name"),
                    }
                )

            newer_runs.sort(key=lambda r: r.get("created_at") or "", reverse=True)

            payload = {
                "original_run_id": tracked_id,
                "original_url": tracked.get("html_url")
                or f"https://github.com/{repo}/actions/runs/{tracked_id}",
                "original_status": tracked.get("status"),
                "original_conclusion": tracked.get("conclusion"),
                "original_created_at": created_at,
                "branch": head_branch,
                "workflow_id": workflow_id,
                "event": event,
                "newer_runs": newer_runs,
            }
            logger.info(
                "listed_newer_workflow_runs",
                run_id=tracked_id,
                branch=head_branch,
                newer_count=len(newer_runs),
            )
            return json.dumps(payload)

    def _fetch_workflow_run_jobs(
        self, client: httpx.Client, repo: str, run_id: str
    ) -> list[dict]:
        jobs: list[dict] = []
        jobs_url = f"{_GITHUB_API}/repos/{repo}/actions/runs/{run_id}/jobs"

        for page in range(
            1, settings.RELEASE_AUTOMATION_GITHUB_JOBS_MAX_PAGINATION_PAGES + 1
        ):
            response = client.get(
                jobs_url,
                headers=self._headers(repo),
                params={
                    "per_page": settings.RELEASE_AUTOMATION_GITHUB_JOBS_PER_PAGE,
                    "page": page,
                },
                timeout=30,
            )
            response.raise_for_status()
            batch = response.json().get("jobs", [])
            jobs.extend(batch)
            if len(batch) < settings.RELEASE_AUTOMATION_GITHUB_JOBS_PER_PAGE:
                return jobs

        logger.warning(
            "Workflow run %s jobs pagination stopped at max page %s (%s jobs fetched); "
            "additional pages were not requested.",
            run_id,
            settings.RELEASE_AUTOMATION_GITHUB_JOBS_MAX_PAGINATION_PAGES,
            len(jobs),
        )
        return jobs

    def get_workflow_run_output(
        self, repo: str, run_id: str, job_name_filter: str | None = None
    ) -> str:
        """Fetch stdout from every job in a completed GitHub Actions workflow run."""
        repo_error = self.validate_repo(repo)
        if repo_error:
            return repo_error

        logger.info("fetching_job_output_for_run_on", run_id=run_id, repo=repo)

        run_url = f"https://github.com/{repo}/actions/runs/{run_id}"
        needle = (job_name_filter or "").strip().lower()

        with httpx.Client() as client:
            try:
                run_response = client.get(
                    f"{_GITHUB_API}/repos/{repo}/actions/runs/{run_id}",
                    headers=self._headers(repo),
                    timeout=30,
                )
                run_response.raise_for_status()
            except (httpx.HTTPStatusError, httpx.RequestError) as e:
                return f"Error: Could not fetch workflow run {run_id}: {e}"

            run_data = run_response.json()
            run_conclusion = run_data.get("conclusion")
            run_status = run_data.get("status")
            run_name = run_data.get("name", "")

            try:
                jobs = self._fetch_workflow_run_jobs(client, repo, run_id)
            except (httpx.HTTPStatusError, httpx.RequestError) as e:
                return f"Error: Could not fetch jobs for run {run_id}: {e}"

            if needle:
                jobs = [j for j in jobs if needle in (j.get("name") or "").lower()]
                if not jobs:
                    return (
                        f"No jobs matched job_name_filter={job_name_filter!r} for run {run_id}. "
                        f"Open the run to see job names: {run_url}"
                    )

            if not jobs:
                return "No jobs found for this run."

            n = len(jobs)
            header_budget = 900 + 200 * n
            pool = max(
                0,
                settings.RELEASE_AUTOMATION_MAX_COMBINED_LOG_OUTPUT_CHARS
                - header_budget,
            )
            share = pool // max(n, 1)
            per_job_cap = min(
                settings.RELEASE_AUTOMATION_MAX_PER_JOB_LOG_OUTPUT_CHARS,
                max(500, share),
            )

            sections: list[str] = [
                "## Workflow run (GitHub API — use for overall pass/fail)",
                f"- **conclusion**: `{run_conclusion}`",
                f"- **status**: `{run_status}`",
                f"- **name**: {run_name}",
                f"- **url**: {run_url}",
                "",
                "Job headers show each job's **conclusion** from the API. Do not treat "
                "words like `[SUCCESS]` inside log bodies as the job outcome.",
                "",
            ]
            if needle:
                sections.append(
                    f"(Filtered to jobs matching job_name_filter={job_name_filter!r}; "
                    f"per-job log cap for this response: {per_job_cap} characters.)"
                )
                sections.append("")

            for job in jobs:
                job_name = job.get("name", "unknown")
                job_id = job.get("id")
                conclusion = (
                    job.get("conclusion") or job.get("status", "unknown")
                ).upper()
                if job_id is None:
                    sections.append(
                        f"=== Job: {job_name} [API conclusion: {conclusion}] ==="
                    )
                    sections.append(
                        "(GitHub API returned no job id — cannot fetch logs.)"
                    )
                    sections.append("")
                    continue

                sections.append(
                    f"=== Job: {job_name} [API conclusion: {conclusion}] ==="
                )

                logs_url = f"{_GITHUB_API}/repos/{repo}/actions/jobs/{job_id}/logs"
                try:
                    logs_response = client.get(
                        logs_url,
                        headers=self._headers(repo),
                        follow_redirects=True,
                        timeout=60,
                    )
                    logs_response.raise_for_status()
                except (httpx.HTTPStatusError, httpx.RequestError) as e:
                    logger.warning(
                        "could_not_fetch_logs_for_job", job_id=job_id, error=e
                    )
                    sections.append(f"(could not fetch logs: {e})")
                    sections.append("")
                    continue

                clean_lines: list[str] = []
                for raw_line in logs_response.text.splitlines():
                    cleaned_line = _STRIP_TS.sub("", raw_line)
                    cleaned_line = _STRIP_ANSI.sub("", cleaned_line)
                    cleaned_line = _SECRET_PATTERNS.sub(r"\1***", cleaned_line)
                    if cleaned_line.strip() and not _NOISE.search(cleaned_line):
                        clean_lines.append(cleaned_line)

                job_body = "\n".join(clean_lines)
                sections.append(truncate_job_log_for_llm(job_body, per_job_cap))
                sections.append("")

        output = "\n".join(sections)
        if len(output) > settings.RELEASE_AUTOMATION_MAX_COMBINED_LOG_OUTPUT_CHARS:
            omitted = (
                len(output) - settings.RELEASE_AUTOMATION_MAX_COMBINED_LOG_OUTPUT_CHARS
            )
            output = (
                output[: settings.RELEASE_AUTOMATION_MAX_COMBINED_LOG_OUTPUT_CHARS]
                + f"\n\n...[truncated — {omitted} chars omitted from combined output]..."
            )
        return output

    def list_repo_workflows(self, repo: str) -> str:
        """List all GitHub Actions workflows in a repository."""
        repo_error = self.validate_repo(repo)
        if repo_error:
            return repo_error

        logger.info("listing_workflows_for", repo=repo)

        url = f"{_GITHUB_API}/repos/{repo}/actions/workflows"
        with httpx.Client() as client:
            try:
                response = client.get(
                    url,
                    headers=self._headers(repo),
                    params={"per_page": 100},
                    timeout=30,
                )
                response.raise_for_status()
            except httpx.HTTPStatusError as e:
                return f"Error: Could not list workflows for {repo}: {e}"
            except httpx.RequestError as e:
                return f"Error: Network error listing workflows for {repo}: {e}"

        workflows = response.json().get("workflows", [])
        if not workflows:
            return f"No workflows found in {repo}."

        lines = [f"Workflows in `{repo}` ({len(workflows)} total):\n"]
        for wf in workflows:
            filename = wf.get("path", "").split("/")[-1]
            state = wf.get("state", "unknown")
            lines.append(f"  • {wf['name']}")
            lines.append(f"    ID: {wf['id']}  |  File: {filename}  |  State: {state}")
            lines.append(
                f"    Use ID `{wf['id']}` in get_repo_workflow_inputs and trigger_github_workflow — stable across file renames."
            )
        return "\n".join(lines)

    def get_repo_workflow_inputs(  # noqa: PLR0911, PLR0912, PLR0915
        self, repo: str, workflow_id: str, ref: str = "master"
    ) -> str:
        """Fetch the workflow_dispatch inputs for a workflow from any repository."""
        repo_error = self.validate_repo(repo)
        if repo_error:
            return repo_error

        logger.info(
            "fetching_inputs_for_workflow_in",
            workflow_id=workflow_id,
            repo=repo,
            ref=ref,
        )

        with httpx.Client() as client:
            if workflow_id.isdigit():
                meta_url = f"{_GITHUB_API}/repos/{repo}/actions/workflows/{workflow_id}"
                try:
                    meta_response = client.get(
                        meta_url, headers=self._headers(repo), timeout=10
                    )
                    meta_response.raise_for_status()
                except httpx.HTTPStatusError as e:
                    if e.response.status_code == HTTPStatus.NOT_FOUND:
                        return (
                            f"Error: Workflow ID '{workflow_id}' not found in {repo}. "
                            f"Use list_repo_workflows to see available workflow IDs."
                        )
                    return f"Error: Could not resolve workflow ID '{workflow_id}': {e}"
                except httpx.RequestError as e:
                    return f"Error: Network error resolving workflow ID: {e}"

                path = meta_response.json().get("path", "")
                workflow_file = path.split("/")[-1]
                logger.info(
                    "resolved_workflow_id",
                    workflow_id=workflow_id,
                    workflow_file=workflow_file,
                )
            else:
                workflow_file = workflow_id

            url = (
                f"{_GITHUB_API}/repos/{repo}/contents/.github/workflows/{workflow_file}"
            )
            try:
                response = client.get(
                    url, headers=self._headers(repo), params={"ref": ref}, timeout=30
                )
                response.raise_for_status()
            except httpx.HTTPStatusError as e:
                if e.response.status_code == HTTPStatus.NOT_FOUND:
                    return (
                        f"Error: Workflow file '{workflow_file}' not found in {repo}@{ref}. "
                        f"Use list_repo_workflows to see available workflow IDs."
                    )
                return f"Error: Could not fetch workflow file: {e}"
            except httpx.RequestError as e:
                return f"Error: Network error fetching workflow file: {e}"

            content_b64 = response.json().get("content", "")

        try:
            raw_yaml = base64.b64decode(content_b64).decode("utf-8")
            wf_data = yaml.safe_load(raw_yaml)
        except Exception as e:
            return f"Error: Could not parse workflow YAML: {e}"

        on_block = wf_data.get("on") or wf_data.get(True) or {}
        if isinstance(on_block, dict):
            wd = on_block.get("workflow_dispatch") or {}
        else:
            return f"Error: Could not read 'on:' block from {workflow_file}."

        if wd is None:
            return f"Workflow '{workflow_file}' does not support workflow_dispatch — it cannot be triggered manually."

        wf_name = wf_data.get("name", workflow_file)
        lines = [
            f"Workflow: {wf_name}",
            f"ID:       {workflow_id}",
            f"File:     {workflow_file}",
            f"Repo:     {repo}",
            f"Ref:      {ref}",
            "",
        ]

        inputs = wd.get("inputs") if isinstance(wd, dict) else None
        if not inputs:
            lines.append(
                "This workflow supports workflow_dispatch but has no inputs — trigger it with no inputs."
            )
            return "\n".join(lines)

        lines.append("Inputs:")
        for name, raw_spec in inputs.items():
            spec = raw_spec if isinstance(raw_spec, dict) else {}
            input_type = spec.get("type", "string")
            required = spec.get("required", False)
            default = spec.get("default", "")
            description = spec.get("description", "")
            options = spec.get("options", [])

            req_label = "required" if required else "optional"
            default_label = f", default: `{default}`" if default != "" else ""
            lines.append(f"  • {name}  ({input_type}, {req_label}{default_label})")
            if description:
                lines.append(f"    {description}")
            if options:
                lines.append(f"    Options: {', '.join(str(o) for o in options)}")

        return "\n".join(lines)
