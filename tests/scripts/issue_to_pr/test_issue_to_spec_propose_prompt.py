"""Issue-to-Spec propose prompt skips Slack-only work."""

from scripts.issue_to_pr import run_issue_to_spec_agent as runner
from scripts.issue_to_pr.preflight import IssueContext
from src.utils.spec_ci_unattended import ISSUE_TO_SPEC_CI_SKIP_PROMPT


def test_propose_prompt_skips_canvas_and_unused_ui_skills() -> None:
    issue = IssueContext(
        repository="owner/repo",
        number=7,
        title="Add order cap",
        body="Cap checkouts at 10k.",
        state="open",
        html_url="https://github.com/owner/repo/issues/7",
        labels=["create-spec"],
        default_branch="master",
    )
    prompt = runner._build_propose_prompt(issue, "monalisa", "run-1")
    assert ISSUE_TO_SPEC_CI_SKIP_PROMPT in prompt
    assert "pipeline_run_id: run-1" in prompt


def test_record_stage_merges_queued_job_id(monkeypatch) -> None:
    recorded: list[dict] = []
    monkeypatch.setattr(
        runner,
        "record_from_env",
        lambda **kwargs: recorded.append(kwargs) or True,
    )
    issue = IssueContext(
        repository="owner/repo",
        number=7,
        title="Add order cap",
        body="Cap checkouts at 10k.",
        state="open",
        html_url="https://github.com/owner/repo/issues/7",
        labels=["create-spec"],
        default_branch="master",
    )
    job_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    runner._record_stage(
        status="dispatched",
        issue=issue,
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
        actor="actions",
        dispatch_inputs={
            "repository": issue.repository,
            "issue_number": str(issue.number),
            "ci_browser_job_id": job_id,
        },
    )
    assert recorded
    assert recorded[0]["dispatch_inputs"]["ci_browser_job_id"] == job_id
    assert recorded[0]["dispatch_inputs"]["repository"] == "owner/repo"
