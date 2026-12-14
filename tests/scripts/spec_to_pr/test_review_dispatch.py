"""Both independent reviewers start before correlation polling."""

import json
from collections import Counter

import httpx
import pytest

from scripts.spec_to_pr import review_fix_loop as loop


@pytest.mark.parametrize("missing_code_run", [False, True])
def test_dispatches_both_reviews_before_polling_and_requires_both(
    monkeypatch, missing_code_run
):
    posted = []
    polls = Counter()
    waits = []

    def respond(request):
        workflow = request.url.path.split("/workflows/")[1].split("/")[0]
        if request.method == "POST":
            payload = json.loads(request.content)
            assert payload["inputs"]["expected_head_sha"] == "a" * 40
            assert payload["inputs"]["autofix_mode"] == "true"
            posted.append(workflow)
            return httpx.Response(204)
        assert len(posted) == 2
        polls[workflow] += 1
        code = workflow == "ai-code-pr-review-dispatch.yml"
        review = loop._REVIEWS[0 if code else 1]
        if code and (missing_code_run or polls[workflow] < 3):
            return httpx.Response(200, json={"workflow_runs": []})
        return httpx.Response(
            200,
            json={
                "workflow_runs": [
                    {
                        "id": 1 if code else 2,
                        "html_url": "https://github.com/your-org/conductor/actions/runs/1",
                        "display_title": f"{review.display_prefix} owner/repo#7 [test:1]",
                        "created_at": "2026-09-04T00:00:00Z",
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(loop.httpx, "Client", lambda **_: client)
    monkeypatch.setattr(loop, "_fresh_token", lambda _org, fallback: fallback)
    monkeypatch.setattr(
        loop.time, "time", lambda: loop._parse_github_time("2026-09-04T00:00:00Z")
    )
    monkeypatch.setattr(loop.time, "sleep", waits.append)
    args = {
        "repository": "owner/repo",
        "pr_number": 7,
        "correlation_id": "test",
        "cycle": 1,
        "expected_head_sha": "a" * 40,
        "hub_token": "test",
    }
    if missing_code_run:
        with pytest.raises(loop.ReviewLoopError, match="code_review"):
            loop._dispatch_review_workflows(**args)
        assert len(waits) == 12
    else:
        runs = loop._dispatch_review_workflows(**args)
        assert set(runs) == {"code_review", "security_review"}
        assert len(waits) == 3
    assert polls["ai-security-pr-review-dispatch.yml"] == 1
