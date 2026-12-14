"""File GitHub issues for actionable review findings and dispatch them to issue-to-spec.

Used by the code review and security review CI scripts
(``scripts/review/ai_code_pr_review.py``, ``scripts/security_review/ai_security_pr_review.py``)
after a review has been posted, to close the loop back into
``ai-issue-to-spec-dispatch.yml``.

Not an ADK tool. Those scripts run as plain CI scripts with no ADK session, so
the authz-gated ``GitHubActionsToolkit.trigger_github_workflow``
(``src/tools/github_actions_dispatch.py``) can't be used here — its
``@require_access`` decorator resolves access from a Slack-orchestrator-bound
context var that a bare script never sets, and fails closed under
``AUTHZ_STRICT_MODE``. This module talks to the GitHub REST API directly
instead, the same way these scripts already post reviews and Slack messages.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection
from dataclasses import dataclass

import httpx

from scripts.workflow_runs.recorder import resolve_actor
from src.logging import get_logger
from src.utils import github_app_auth

logger = get_logger(__name__)

_GITHUB_API = "https://api.github.com"
_HUB_REPO = "your-org/conductor"
_HUB_ORG = "your-org"
_ISSUE_TO_SPEC_WORKFLOW = "ai-issue-to-spec-dispatch.yml"
_HUB_REF = "master"

ACTIONABLE_SEVERITIES = frozenset({"CRITICAL", "HIGH"})

_SECTION_HEADER_RE = re.compile(r"^###\s+.*$", re.MULTILINE)
_SEVERITY_IN_HEADER_RE = re.compile(r"\b(CRITICAL|HIGH|MEDIUM|LOW)\b", re.I)

# code_reviewer template: "1. **[file.ts:184]** Brief issue description."
_CODE_REVIEW_ITEM_RE = re.compile(
    r"^\d+\.\s+\*\*\[(?P<location>[^\]]+)\]\*\*\s*(?P<title>.+)$",
    re.MULTILINE,
)
# security_reviewer template: "#### [Issue Title]" + "- **Location:** `file.py:42`"
_SECURITY_ITEM_HEADER_RE = re.compile(r"^####\s+(?P<title>.+)$", re.MULTILINE)
_SECURITY_LOCATION_RE = re.compile(
    r"^-\s+\*\*Location:\*\*\s*`(?P<location>[^`]+)`", re.MULTILINE
)


@dataclass(frozen=True)
class Finding:
    severity: str
    title: str
    location: str
    detail: str


def _iter_severity_sections(review_body: str) -> list[tuple[str, str]]:
    """Split a review body into (severity, section_text) pairs by ``### `` headers."""
    headers = list(_SECTION_HEADER_RE.finditer(review_body))
    sections: list[tuple[str, str]] = []
    for idx, header in enumerate(headers):
        severity_match = _SEVERITY_IN_HEADER_RE.search(header.group(0))
        if not severity_match:
            continue
        start = header.end()
        end = headers[idx + 1].start() if idx + 1 < len(headers) else len(review_body)
        sections.append((severity_match.group(1).upper(), review_body[start:end]))
    return sections


def parse_code_review_findings(
    review_body: str,
    *,
    severities: Collection[str] = ACTIONABLE_SEVERITIES,
) -> list[Finding]:
    """Extract selected findings from a code_reviewer Template A/B review body."""
    findings: list[Finding] = []
    for severity, section in _iter_severity_sections(review_body):
        if severity not in severities:
            continue
        items = list(_CODE_REVIEW_ITEM_RE.finditer(section))
        for idx, item in enumerate(items):
            start = item.end()
            end = items[idx + 1].start() if idx + 1 < len(items) else len(section)
            detail = (item.group(0) + section[start:end]).strip()
            findings.append(
                Finding(
                    severity=severity,
                    title=item.group("title").strip(),
                    location=item.group("location").strip(),
                    detail=detail,
                )
            )
    return findings


def parse_security_review_findings(
    review_body: str,
    *,
    severities: Collection[str] = ACTIONABLE_SEVERITIES,
) -> list[Finding]:
    """Extract selected findings from a security_reviewer Template A/B review body."""
    findings: list[Finding] = []
    for severity, section in _iter_severity_sections(review_body):
        if severity not in severities:
            continue
        item_headers = list(_SECURITY_ITEM_HEADER_RE.finditer(section))
        for idx, item in enumerate(item_headers):
            start = item.end()
            end = (
                item_headers[idx + 1].start()
                if idx + 1 < len(item_headers)
                else len(section)
            )
            item_body = section[start:end]
            location_match = _SECURITY_LOCATION_RE.search(item_body)
            findings.append(
                Finding(
                    severity=severity,
                    title=item.group("title").strip(),
                    location=(
                        location_match.group("location").strip()
                        if location_match
                        else ""
                    ),
                    detail=(item.group(0) + item_body).strip(),
                )
            )
    return findings


def finding_fingerprint(repository: str, source: str, finding: Finding) -> str:
    """Stable short hash identifying this finding, used to dedup filed issues."""
    raw = f"{repository}|{source}|{finding.location}|{finding.title}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _finding_issue_exists(token: str, repository: str, fingerprint: str) -> bool:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    query = f'repo:{repository} is:issue is:open "finding-fingerprint: {fingerprint}"'
    with httpx.Client(timeout=15.0) as client:
        resp = client.get(
            f"{_GITHUB_API}/search/issues", headers=headers, params={"q": query}
        )
    if resp.status_code != 200:
        logger.warning(
            "finding_dedup_search_failed", status=resp.status_code, body=resp.text[:200]
        )
        return False
    return bool(resp.json().get("total_count"))


def _create_finding_issue(
    token: str,
    repository: str,
    pr_number: int,
    source: str,
    finding: Finding,
) -> dict | None:
    fingerprint = finding_fingerprint(repository, source, finding)
    if _finding_issue_exists(token, repository, fingerprint):
        logger.info(
            "finding_issue_already_open",
            fingerprint=fingerprint,
            location=finding.location,
        )
        return None

    pr_url = f"https://github.com/{repository}/pull/{pr_number}"
    title = f"[{source}] {finding.severity}: {finding.title}"[:250]
    body = (
        f"Automated **{source}** finding from {pr_url}.\n\n"
        f"**Severity:** {finding.severity}\n"
        f"**Location:** `{finding.location or 'unknown'}`\n\n"
        f"{finding.detail}\n\n"
        f"<!-- finding-fingerprint: {fingerprint} -->"
    )
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    payload = {
        "title": title,
        "body": body,
        "labels": ["automated-finding", f"source:{source}"],
    }
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{_GITHUB_API}/repos/{repository}/issues", headers=headers, json=payload
        )
    if resp.status_code != 201:
        logger.warning(
            "finding_issue_create_failed", status=resp.status_code, body=resp.text[:300]
        )
        return None

    data = resp.json()
    logger.info(
        "finding_issue_created", number=data.get("number"), url=data.get("html_url")
    )
    return data


def _dispatch_issue_to_spec(repository: str, issue_number: int) -> None:
    hub_token = github_app_auth.resolve_token(_HUB_ORG)
    if not hub_token:
        logger.warning(
            "issue_to_spec_dispatch_skipped_no_hub_token",
            repository=repository,
            issue_number=issue_number,
        )
        return

    payload = {
        "ref": _HUB_REF,
        "inputs": {
            "repository": repository,
            "issue_number": str(issue_number),
            "github_actor": resolve_actor("conductor-bot"),
            "skip_if_pr_exists": "true",
        },
    }
    headers = {
        "Authorization": f"Bearer {hub_token}",
        "Accept": "application/vnd.github+json",
    }
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{_GITHUB_API}/repos/{_HUB_REPO}/actions/workflows/{_ISSUE_TO_SPEC_WORKFLOW}/dispatches",
            headers=headers,
            json=payload,
        )
    if resp.status_code not in (200, 204):
        logger.warning(
            "issue_to_spec_dispatch_failed",
            status=resp.status_code,
            body=resp.text[:300],
        )
    else:
        logger.info(
            "issue_to_spec_dispatched", repository=repository, issue_number=issue_number
        )


def file_and_dispatch_findings(
    token: str,
    repository: str,
    pr_number: int,
    source: str,
    findings: list[Finding],
) -> list[dict]:
    """File one GitHub issue per finding and dispatch each to issue-to-spec.

    Best-effort per finding: a failure filing or dispatching one finding is
    logged and does not stop the remaining findings or fail the caller.
    """
    filed: list[dict] = []
    for finding in findings:
        try:
            issue = _create_finding_issue(token, repository, pr_number, source, finding)
        except httpx.HTTPError as exc:
            logger.warning("finding_issue_create_error", error=str(exc))
            continue
        if not issue:
            continue
        filed.append(issue)
        try:
            _dispatch_issue_to_spec(repository, issue["number"])
        except httpx.HTTPError as exc:
            logger.warning("issue_to_spec_dispatch_error", error=str(exc))
    return filed
