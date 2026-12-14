"""Deterministic, code-driven review-fix loop for issue-to-PR CI runs.

The agent reliably stops right after creating the PR, so leaving the review-fix
loop to the model is unreliable. This module drives the loop in code instead:
each cycle it deterministically fetches the PR diff and runs an LLM reviewer, and
only the *fix application* is delegated back to the agent (which owns the local
fork checkout). The number of cycles therefore no longer depends on the model
choosing to continue.
"""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404
import textwrap
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from src.config.settings import settings
from src.llm.auxiliary_completion import auxiliary_acompletion_content
from src.logging import get_logger
from src.tools.github_review import (
    create_code_reviewer_access_validator,
    create_review_github_tools,
)

logger = get_logger(__name__)

# Severities that must be fixed; LOW is reported but never triggers a fix cycle.
_ACTIONABLE = frozenset({"CRITICAL", "HIGH", "MEDIUM"})

# ---------------------------------------------------------------------------
# Local scanner helpers — lightweight pre-pass for the security review
# ---------------------------------------------------------------------------

_SCANNER_TIMEOUT = 120


def _run_scanner_cmd(argv: list[str], cwd: str | None = None) -> str:
    """Run a scanner binary; return its combined output or a skip message."""
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603 — fixed argv, no shell
            argv,
            check=False,
            capture_output=True,
            text=True,
            timeout=_SCANNER_TIMEOUT,
            cwd=cwd,
        )
        return (result.stdout + result.stderr).strip()
    except FileNotFoundError:
        return f"[{argv[0]}: binary not found — skipping]"
    except subprocess.TimeoutExpired:
        return f"[{argv[0]}: timed out after {_SCANNER_TIMEOUT}s]"
    except Exception as exc:  # noqa: BLE001
        return f"[{argv[0]}: error — {exc}]"


def run_local_security_scanners(
    clone_path: str, changed_files: list[str] | None = None
) -> str:
    """Run a deterministic set of static security scanners against *clone_path*.

    Returns a compact multi-section text summary suitable for injection into the
    security review LLM prompt.  Each scanner degrades gracefully when absent.

    ponytail: subset of the full agent tool palette — covers the highest-signal
      scanners that are always installed in CI.  Ceiling: no dynamic/DAST tools.
      Upgrade path: call get_agent_tools() scanners directly when running in-process.
    """
    sections: list[str] = []
    files = changed_files or []

    out = _run_scanner_cmd(
        ["semgrep", "scan", "--config=auto", "--quiet", "--text", clone_path]
    )
    sections.append(f"### semgrep\n{out[:3000] if len(out) > 3000 else out}")

    out = _run_scanner_cmd(
        [
            "gitleaks",
            "detect",
            "--source",
            clone_path,
            "--no-git",
            "--report-format",
            "table",
        ]
    )
    sections.append(f"### gitleaks\n{out[:2000] if len(out) > 2000 else out}")

    has_python = any(f.endswith(".py") for f in files) or True  # always run if unclear
    if has_python:
        out = _run_scanner_cmd(["bandit", "-r", clone_path, "-f", "text"])
        sections.append(f"### bandit\n{out[:2000] if len(out) > 2000 else out}")

    out = _run_scanner_cmd(
        [
            "trivy",
            "fs",
            "--scanners",
            "vuln,secret,config",
            "--format",
            "table",
            clone_path,
        ]
    )
    sections.append(f"### trivy\n{out[:3000] if len(out) > 3000 else out}")

    summary = "\n\n".join(sections)
    logger.info("local_security_scanners_complete", sections=len(sections))
    return summary


# Cap the diff sent to the reviewer so a huge PR can't blow the context budget.
_MAX_DIFF_CHARS = 60_000
# Cap on the scanner pre-pass summary so it can't crowd out the actual diff
# when both are packed into the same prompt (see _enhanced_security_review).
_MAX_PRE_SCAN_SUMMARY_CHARS = 15_000
_JSON_ARRAY = re.compile(r"\[.*\]", re.DOTALL)

_review_reader = create_review_github_tools(create_code_reviewer_access_validator())

_REVIEW_SYSTEM_PROMPT = textwrap.dedent(
    """
    You are a senior code reviewer. Review the unified diff and report only real
    defects introduced by the CHANGED lines, using these severity tiers:
    - CRITICAL: security vulnerabilities (injection, auth bypass, exposed secrets,
      path traversal, prompt injection), deployment blockers (syntax/type errors,
      missing imports, breaking API changes), thread-safety issues, missing timeouts
      on network calls.
    - HIGH: uncaught exceptions, missing error handling, unvalidated inputs, unclosed
      resources, N+1 queries, data-corruption risks.
    - MEDIUM: code quality, duplication, missing tests for new logic, misleading names.
    - LOW: minor style or optional optimizations.

    Output ONLY a JSON array (no prose, no markdown code fences). Each element:
    {"severity": "CRITICAL|HIGH|MEDIUM|LOW", "location": "file:line or file",
     "issue": "what is wrong", "fix": "the minimal correct fix"}
    Never invent issues. If the diff is clean, output exactly [].
    """
).strip()


@dataclass(frozen=True)
class Finding:
    """A single reviewer finding."""

    severity: str
    location: str
    issue: str
    fix: str


_SECURITY_SYSTEM_PROMPT = textwrap.dedent(
    """
    You are a senior security engineer. Review the unified diff for security vulnerabilities
    introduced by the CHANGED lines, using these severity tiers:
    - CRITICAL: security vulnerabilities — injection (SQL/command/XSS/SSRF/XXE/path traversal),
      authentication/authorization bypass, exposed secrets/hardcoded credentials, unsafe
      deserialization, prompt injection, CSRF missing on state-changing endpoints,
      insecure cryptography (weak algorithms, hardcoded keys), container running as root,
      secrets in Docker layers.
    - HIGH: missing input validation on user-controlled data, missing rate limiting on
      authentication/checkout endpoints, unvalidated redirects, missing security headers
      (HSTS, CSP, X-Frame-Options), weak cookie flags (missing Secure/HttpOnly/SameSite),
      insecure dependency with known CVE, missing timeouts on outbound requests.
    - MEDIUM: verbose error messages leaking internals, missing audit logging on sensitive
      actions, security-relevant TODOs left in code.
    - LOW: minor hardening improvements, informational notes.

    Output ONLY a JSON array (no prose, no markdown code fences). Each element:
    {"severity": "CRITICAL|HIGH|MEDIUM|LOW", "location": "file:line or file",
     "issue": "what is wrong and why it is dangerous", "fix": "the minimal correct fix"}
    Never invent issues. If the diff has no security issues, output exactly [].
    """
).strip()


async def security_review_diff(
    diff: str, *, model: str, temperature: float
) -> list[Finding]:
    """Run the LLM security reviewer on a unified diff and return parsed findings."""
    capped = (
        diff
        if len(diff) <= _MAX_DIFF_CHARS
        else diff[:_MAX_DIFF_CHARS] + "\n...[diff truncated for security review]..."
    )
    text = await auxiliary_acompletion_content(
        model=model,
        messages=[
            {"role": "system", "content": _SECURITY_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Unified diff to security-review:\n\n{capped}",
            },
        ],
        temperature=temperature,
    )
    return parse_review_findings(text)


def parse_review_findings(text: str) -> list[Finding]:
    """Parse the reviewer's JSON array response into findings (robust to noise)."""
    match = _JSON_ARRAY.search(text or "")
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
    except (ValueError, TypeError):
        logger.warning("review_findings_parse_failed", preview=(text or "")[:200])
        return []
    if not isinstance(items, list):
        return []

    findings: list[Finding] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        findings.append(
            Finding(
                severity=str(item.get("severity", "")).strip().upper(),
                location=str(item.get("location", "")).strip(),
                issue=str(item.get("issue", "")).strip(),
                fix=str(item.get("fix", "")).strip(),
            )
        )
    return findings


def actionable_findings(findings: list[Finding]) -> list[Finding]:
    """Return only CRITICAL/HIGH/MEDIUM findings (the ones worth a fix cycle)."""
    return [f for f in findings if f.severity in _ACTIONABLE]


def format_findings(findings: list[Finding]) -> str:
    """Render findings as a numbered, human/agent-readable list."""
    return "\n".join(
        f"{i}. [{f.severity}] {f.location or '(unspecified location)'}\n"
        f"   Issue: {f.issue}\n"
        f"   Suggested fix: {f.fix}"
        for i, f in enumerate(findings, 1)
    )


def fetch_pr_diff(repository: str, pr_number: int) -> str:
    """Fetch the PR diff via the shared gh-backed review tool."""
    return _review_reader.get_pull_request_diff(
        repository=repository, pr_number=pr_number
    )


def _is_bad_diff(diff: str) -> bool:
    return not diff or diff.startswith(("Failed", "Access denied", "Error"))


async def review_diff(diff: str, *, model: str, temperature: float) -> list[Finding]:
    """Run the LLM reviewer on a unified diff and return parsed findings."""
    capped = (
        diff
        if len(diff) <= _MAX_DIFF_CHARS
        else diff[:_MAX_DIFF_CHARS] + "\n...[diff truncated for review]..."
    )
    text = await auxiliary_acompletion_content(
        model=model,
        messages=[
            {"role": "system", "content": _REVIEW_SYSTEM_PROMPT},
            {"role": "user", "content": f"Unified diff to review:\n\n{capped}"},
        ],
        temperature=temperature,
    )
    return parse_review_findings(text)


def build_fix_prompt(
    *,
    repository: str,
    issue_number: int,
    pr_url: str,
    pr_number: int,
    findings: list[Finding],
    cycle: int,
    max_cycles: int,
) -> str:
    """Agent prompt instructing it to fix specific findings and push to the PR branch."""
    return textwrap.dedent(
        f"""
        Code review cycle {cycle} of {max_cycles} for PR {pr_url}
        ({repository}#{issue_number}, PR #{pr_number}).

        A code reviewer found the following actionable issues in the current PR diff.
        Fix EACH one with the minimal correct change, in the fork and branch you already
        have checked out locally from your earlier steps (re-clone the fork if it is no
        longer present). Do NOT open a new PR.

        Findings to fix:
        {format_findings(findings)}

        Steps:
        1. Apply the minimal fix for each finding above.
        2. Validate with the appropriate toolchain when available.
        3. Push the fixes to the SAME branch with `push_files` (do NOT open a new PR).
        4. Call `update_pull_request_description` with the full updated PR body reflecting
           the latest changes (Summary, Validation, Issue, Notes).
        5. Report what you changed for each finding.

        Do not address LOW / style-only matters. Do not dispatch any external review workflow.
        """
    ).strip()


async def run_review_fix_loop(
    *,
    repository: str,
    issue_number: int,
    pr_url: str,
    pr_number: int,
    model: str,
    temperature: float,
    max_cycles: int,
    run_fix_turn: Callable[[str], Awaitable[str]],
    fetch_diff: Callable[[str, int], str] = fetch_pr_diff,
    review: Callable[..., Awaitable[list[Finding]]] = review_diff,
    security_review: Callable[..., Awaitable[list[Finding]]] = security_review_diff,
    pre_scan_summary: str = "",
) -> str:
    """Drive the review-fix loop deterministically; return a markdown summary.

    Each cycle: fetch diff → review → if no actionable findings stop (clean); else
    delegate the fixes to ``run_fix_turn`` (an agent turn) and repeat, up to
    ``max_cycles``. Dependencies are injected so the loop is unit-testable without
    network or model calls.

    ``pre_scan_summary``: optional output from a local scanner pre-pass (semgrep,
    gitleaks, trivy, etc.).  When provided and ISSUE_TO_PR_SECURITY_REVIEW_ENABLED
    is true, it is prepended to the diff in the first cycle's security review prompt
    so the LLM can reference concrete scanner findings.
    """
    # When a pre-pass scan summary is available, wrap the security_review callable
    # so the first cycle's LLM call receives both the static scanner output and
    # the diff. Only cycle 1 gets the pre-pass — later cycles review the (by then
    # possibly stale) scanner snapshot against a diff that has already changed,
    # which would misattribute already-fixed findings.
    if pre_scan_summary and settings.ISSUE_TO_PR_SECURITY_REVIEW_ENABLED:
        _base_security_review = security_review
        _pre_scan_used = False
        capped_summary = (
            pre_scan_summary[:_MAX_PRE_SCAN_SUMMARY_CHARS]
            + "\n...[scanner summary truncated]..."
            if len(pre_scan_summary) > _MAX_PRE_SCAN_SUMMARY_CHARS
            else pre_scan_summary
        )

        async def _enhanced_security_review(
            diff: str, *, model: str, temperature: float
        ) -> list[Finding]:
            nonlocal _pre_scan_used
            if _pre_scan_used:
                return await _base_security_review(
                    diff, model=model, temperature=temperature
                )
            _pre_scan_used = True
            augmented = (
                "Static scanner pre-pass results (reference these in your review):\n"
                f"{capped_summary}\n\n"
                "---\n\n"
                f"Diff to review:\n{diff}"
            )
            return await _base_security_review(
                augmented, model=model, temperature=temperature
            )

        security_review = _enhanced_security_review
    if pr_number <= 0:
        return "Code review loop skipped: could not determine the PR number."

    lines: list[str] = []
    remaining: list[Finding] = []
    cycles_run = 0
    clean = False
    fetch_failed = False

    for cycle in range(1, max_cycles + 1):
        diff = fetch_diff(repository, pr_number)
        if _is_bad_diff(diff):
            lines.append(
                f"Cycle {cycle}: could not fetch PR diff — stopping ({diff[:120]!r})."
            )
            fetch_failed = True
            break
        if not diff.strip():
            clean = True
            cycles_run = cycle
            lines.append(f"Cycle {cycle}: PR diff is empty — nothing to review.")
            break

        cycles_run = cycle
        code_findings = await review(diff, model=model, temperature=temperature)
        sec_findings: list[Finding] = []
        if settings.ISSUE_TO_PR_SECURITY_REVIEW_ENABLED:
            sec_findings = await security_review(
                diff, model=model, temperature=temperature
            )
        actionable = actionable_findings(code_findings + sec_findings)
        if not actionable:
            clean = True
            lines.append(
                f"Cycle {cycle}: review found no CRITICAL/HIGH/MEDIUM findings."
            )
            break

        remaining = actionable
        lines.append(
            f"Cycle {cycle}: {len(actionable)} actionable finding(s):\n"
            f"{format_findings(actionable)}"
        )
        fix_result = await run_fix_turn(
            build_fix_prompt(
                repository=repository,
                issue_number=issue_number,
                pr_url=pr_url,
                pr_number=pr_number,
                findings=actionable,
                cycle=cycle,
                max_cycles=max_cycles,
            )
        )
        lines.append(f"Cycle {cycle}: applied fixes.\n{fix_result.strip()}")

    # If the cycle budget was exhausted while findings remained, do one confirming
    # review so the reported "remaining findings" reflect the latest pushed state.
    if not clean and not fetch_failed and cycles_run == max_cycles:
        diff = fetch_diff(repository, pr_number)
        if not _is_bad_diff(diff):
            remaining = actionable_findings(
                await review(diff, model=model, temperature=temperature)
            )
            clean = not remaining

    if clean:
        status = "clean — no actionable findings remain"
    elif fetch_failed:
        status = "stopped early (diff fetch failed)"
    else:
        status = f"{len(remaining)} actionable finding(s) remain"

    summary = [
        f"Code review loop: {cycles_run} cycle(s) run (max {max_cycles}); {status}."
    ]
    summary.extend(lines or ["No review cycles were run."])
    if remaining and not clean:
        summary.append("Remaining findings:\n" + format_findings(remaining))
    return "\n\n".join(summary)
