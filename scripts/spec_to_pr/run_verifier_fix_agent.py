"""Run one bounded Spec Coder fix turn from a verifier mismatch."""

from __future__ import annotations

import os
import re

from scripts.ci_browser_jobs.client import build_dashboard, run_job
from scripts.issue_to_pr.spec_context import validate_feature_path
from scripts.prompt_safety import UNTRUSTED_GITHUB_CONTENT_WARNING, wrap_untrusted_text

_SPEC_CODER_AGENT = "spec_coder_agent"
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_ACTOR_RE = re.compile(r"[A-Za-z0-9_.@+\[\]-]{1,254}")
_MAX_REPORT_LENGTH = 30_000


def _write_github_output(name: str, value: str) -> None:
    output_path = os.getenv("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def verifier_fix_agent(report: str) -> str:
    """A verdict is not scope metadata; preserve UI tools for unknown scope."""
    return _SPEC_CODER_AGENT


def build_prompt(
    *,
    repository: str,
    pr_number: int,
    feature_path: str,
    actor: str,
    cycle: int,
    report: str,
) -> str:
    """Validate workflow inputs and build the post-verification fix prompt."""
    repository_parts = repository.split("/", 1)
    if (
        len(repository) > 201
        or not _REPOSITORY_RE.fullmatch(repository)
        or any(part.startswith(".") or ".." in part for part in repository_parts)
    ):
        raise ValueError("Invalid repository.")
    if pr_number < 1:
        raise ValueError("Invalid pull request number.")
    if cycle < 1 or cycle > 3:
        raise ValueError("Verifier fix cycle must be between 1 and 3.")
    if not _ACTOR_RE.fullmatch(actor):
        raise ValueError("Invalid actor.")
    if not report.strip() or len(report) > _MAX_REPORT_LENGTH:
        raise ValueError("Verifier report must contain between 1 and 30000 characters.")

    feature_path = validate_feature_path(feature_path)
    evidence = wrap_untrusted_text(
        "verifier_report",
        report,
        "(verifier did not provide mismatch evidence)",
    )
    return f"""
Post-implementation verifier-fix cycle {cycle}.

Repository: {repository}
Existing feature PR: https://github.com/{repository}/pull/{pr_number}
Original OpenSpec change: {feature_path}
Triggered by: {actor}

The deployed preview did not match the approved OpenSpec change. Clone the
repository, check out the existing feature PR head branch, verify each mismatch
against the current code and spec, and fix every real mismatch with the smallest
correct change. Add or update focused tests, run the affected repository gates,
push to the SAME branch, and update the existing PR description when its
validation summary changes.

This is a post-archive fix turn. Do not create a branch or pull request, do not
unarchive or edit OpenSpec artifacts, and do not dispatch review or verifier
workflows. Return the existing PR URL when the push is complete.

{UNTRUSTED_GITHUB_CONTENT_WARNING}

{evidence}
""".strip()


def main() -> None:
    repository = (os.getenv("REPOSITORY") or "").strip()
    actor = (
        os.getenv("VERIFIER_FIX_ACTOR")
        or os.getenv("GITHUB_ACTOR")
        or "quality-automation-verifier"
    ).strip()
    report = os.getenv("VERIFIER_REPORT") or ""
    try:
        pr_number = int((os.getenv("PR_NUMBER") or "").strip())
        cycle = int((os.getenv("VERIFIER_FIX_CYCLE") or "").strip())
    except ValueError as exc:
        raise ValueError("PR_NUMBER and VERIFIER_FIX_CYCLE must be integers.") from exc

    feature_path = (os.getenv("FEATURE_PATH") or "").strip()
    prompt = build_prompt(
        repository=repository,
        pr_number=pr_number,
        feature_path=feature_path,
        actor=actor,
        cycle=cycle,
        report=report,
    )
    result = run_job(
        prompt,
        force_agent=verifier_fix_agent(report),
        created_by=actor,
        timeout_s=int(os.getenv("CI_BROWSER_JOB_TIMEOUT_S", "86400")),
        dashboard=build_dashboard(
            kind="verifier_fix",
            stage="verifier_fix",
            repository=repository,
            created_by=actor,
            pr_number=pr_number,
            feature_path=feature_path,
            cycle=cycle,
            pipeline_run_id=(os.getenv("PIPELINE_RUN_ID") or "").strip(),
            dispatch_inputs={
                "repository": repository,
                "pr_number": str(pr_number),
                **({"feature_path": feature_path} if feature_path else {}),
            },
        ),
    )
    if getattr(result, "queued", False):
        _write_github_output("job_id", result.job_id)
        print(f"Queued ci_browser job {result.job_id}")  # nosec
        return
    if not result.success:
        raise RuntimeError(
            f"Spec Coder verifier fix cycle {cycle} failed (job {result.job_id})."
        )
    print(result.result_text)  # nosec


if __name__ == "__main__":
    main()
