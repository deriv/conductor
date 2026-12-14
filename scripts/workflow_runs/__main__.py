"""CLI: record one builder pipeline lifecycle event from workflow env.

For GitHub Actions steps that move a stage forward without running Python — the
verifier auto-dispatch in ``ai-spec-to-pr-dispatch.yml`` is pure github-script —
so the dashboard shows the stage instead of reporting it as never started.

    python -m scripts.workflow_runs --stage verifier --status dispatched

Repository, issue number and pipeline id come from the same env vars
``record_from_env`` already reads (``REPOSITORY`` / ``TARGET_REPOSITORY``,
``ISSUE_NUMBER`` / ``SOURCE_ISSUE_NUMBER``, ``PIPELINE_RUN_ID``).
"""

from __future__ import annotations

import argparse
import os
import sys

from scripts.workflow_runs.recorder import (
    STAGES,
    STATUSES,
    cancel_active_stages,
    record_from_env,
    record_quality_check_outcome,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts.workflow_runs")
    parser.add_argument("--stage", required=True, choices=sorted(STAGES))
    parser.add_argument("--status", required=True, choices=sorted(STATUSES))
    parser.add_argument(
        "--workflow-id",
        default=None,
        help="Workflow file that owns the stage, e.g. verifier.yml",
    )
    parser.add_argument(
        "--github-run-url",
        default=None,
        help="Run URL of the dispatched workflow; defaults to the current run",
    )
    parser.add_argument(
        "--comment-running",
        action="store_true",
        help="Post a 'running' comment on the source issue (advisory)",
    )
    parser.add_argument(
        "--error-summary",
        default=None,
        help="Short redacted failure reason for the dashboard",
    )
    args = parser.parse_args(argv)

    if args.comment_running:
        from scripts.issue_to_pr.running_notice import post_running_comment

        token = (os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN") or "").strip()
        repo = (os.getenv("TARGET_REPOSITORY") or os.getenv("REPOSITORY") or "").strip()
        raw = (
            os.getenv("SOURCE_ISSUE_NUMBER") or os.getenv("ISSUE_NUMBER") or ""
        ).strip()
        try:
            issue_number = int(raw)
        except ValueError:
            issue_number = 0
        post_running_comment(
            token,
            repo,
            issue_number,
            args.stage,
            run_url=args.github_run_url or None,
        )

    if args.stage == "quality_check":
        recorded = record_quality_check_outcome(
            status=args.status,
            error_summary=args.error_summary,
            # This step only runs when the agent never got queued, so no
            # conductor-server finalize will record (or alert) the outcome.
            notify=True,
        )
    elif args.status == "cancelled":
        # The killed step cannot say which stage it died on, so sweep whatever
        # this pipeline still has open rather than trusting --stage.
        recorded = cancel_active_stages(error_summary=args.error_summary)
    elif not (os.getenv("PIPELINE_RUN_ID") or "").strip():
        print("skipped: no PIPELINE_RUN_ID to correlate", file=sys.stderr)
        return 0
    else:
        kwargs: dict[str, str | None] = {
            "stage": args.stage,
            "status": args.status,
            "workflow_id": args.workflow_id,
            "github_run_url": args.github_run_url or None,
        }
        if args.error_summary:
            kwargs["error_summary"] = args.error_summary
        recorded = record_from_env(**kwargs)
    if not recorded:
        # Monitoring is advisory: never fail a run whose real work already
        # succeeded. record_from_env has already logged the cause.
        print(
            f"warning: could not record {args.stage}={args.status}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
