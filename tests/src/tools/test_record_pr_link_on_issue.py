"""Tests for record_pr_link_on_issue."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from scripts.issue_to_pr.verifier_links import BLOCK_MARKER, parse_links_block
from src.tools import record_pr_link_on_issue as target
from src.utils.github_app_auth import GitHubAppAuthError

REPO = "your-org/your-app"
SPEC_PR = f"https://github.com/{REPO}/pull/12"
IMPL_PR = f"https://github.com/{REPO}/pull/34"
CHANGE = "openspec/changes/align-home-app-ui-to-live-all-pages"
PIPELINE_RUN_ID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture(autouse=True)
def _mute_dashboard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        target, "_dashboard_pipeline_run_id", lambda *_a, **_k: PIPELINE_RUN_ID
    )
    monkeypatch.setattr(target, "lookup_pipeline_run_id", lambda *_a, **_k: None)
    monkeypatch.setattr(
        target, "record_interactive_stage", lambda **_k: (PIPELINE_RUN_ID, False)
    )
    monkeypatch.setattr(target, "validate_github_organization", lambda _url: True)


def _ok_response(*, comment_id: int = 99) -> object:
    class _Response:
        status_code = 201
        text = "created"

        def json(self) -> dict:
            return {
                "id": comment_id,
                "html_url": f"https://github.com/{REPO}/issues/7#issuecomment-{comment_id}",
            }

    return _Response()


def test_posts_spec_pr_comment_and_patches_relates_to() -> None:
    post_calls: list[dict] = []

    def fake_post(url, **kwargs):
        post_calls.append({"url": url, **kwargs})
        return _ok_response()

    with (
        patch.object(
            target.github_app_auth, "installation_token", return_value="app-token"
        ),
        patch.object(target.httpx, "post", side_effect=fake_post),
        patch.object(target, "ensure_relates_to_trailer", return_value=True) as trailer,
        patch.object(target, "set_pull_request_draft_from_url") as mark_ready,
    ):
        result = json.loads(
            target.record_pr_link_on_issue(
                REPO,
                spec_pr_url=SPEC_PR,
                openspec_change=CHANGE,
                issue_number=7,
            )
        )

    assert result["ok"] is True
    assert result["issue_number"] == 7
    assert result["relates_to_patched"] is True
    assert "app-token" not in json.dumps(result)

    assert post_calls[0]["url"].endswith(f"/repos/{REPO}/issues/7/comments")
    assert post_calls[0]["headers"]["Authorization"] == "Bearer app-token"
    body = post_calls[0]["json"]["body"]
    assert SPEC_PR in body
    assert BLOCK_MARKER in body
    links = parse_links_block(body)
    assert links.spec_pr == SPEC_PR
    assert links.openspec_change == CHANGE
    assert links.pipeline_run_id == PIPELINE_RUN_ID
    assert trailer.call_args.args[:4] == ("app-token", REPO, 12, 7)
    mark_ready.assert_not_called()


def test_posts_implementation_pr_on_resolved_issue() -> None:
    with (
        patch.object(
            target.github_app_auth, "installation_token", return_value="app-token"
        ),
        patch.object(target, "resolve_linked_issue", return_value=7),
        patch.object(target.httpx, "post", return_value=_ok_response()) as post,
        patch.object(
            target, "ensure_relates_to_trailer", return_value=False
        ) as trailer,
        patch.object(
            target, "set_pull_request_draft_from_url", return_value=True
        ) as mark_ready,
    ):
        result = json.loads(
            target.record_pr_link_on_issue(
                REPO,
                spec_pr_url=SPEC_PR,
                implementation_pr_url=IMPL_PR,
                openspec_change=CHANGE,
            )
        )

    mark_ready.assert_called_once_with("app-token", IMPL_PR, draft=False)

    body = post.call_args.kwargs["json"]["body"]
    assert IMPL_PR in body
    assert SPEC_PR in body
    links = parse_links_block(body)
    assert links.implementation_pr == IMPL_PR
    assert links.spec_pr == SPEC_PR
    assert result["issue_number"] == 7
    assert result["ok"] is True
    # Spec PR (#12) keeps Relates; distinct impl PR (#34) must get Closes.
    assert [call.args[2] for call in trailer.call_args_list] == [12, 34]


def test_impl_only_still_patches_closes_on_implementation_pr() -> None:
    with (
        patch.object(
            target.github_app_auth, "installation_token", return_value="app-token"
        ),
        patch.object(target.httpx, "post", return_value=_ok_response()),
        patch.object(target, "ensure_relates_to_trailer", return_value=True) as trailer,
        patch.object(target, "set_pull_request_draft_from_url", return_value=True),
    ):
        result = json.loads(
            target.record_pr_link_on_issue(
                REPO,
                implementation_pr_url=IMPL_PR,
                openspec_change=CHANGE,
                issue_number=7,
            )
        )

    assert result["ok"] is True
    assert trailer.call_args.args[:4] == ("app-token", REPO, 34, 7)
    assert trailer.call_args.kwargs["links"].implementation_pr == IMPL_PR


def test_missing_linked_issue_is_skipped_not_fatal() -> None:
    with (
        patch.object(
            target.github_app_auth, "installation_token", return_value="app-token"
        ),
        patch.object(target, "resolve_linked_issue", return_value=None),
        patch.object(target.httpx, "post") as post,
        patch.object(target, "ensure_relates_to_trailer") as trailer,
        patch.object(
            target, "set_pull_request_draft_from_url", return_value=True
        ) as mark_ready,
    ):
        result = json.loads(
            target.record_pr_link_on_issue(
                REPO, spec_pr_url=SPEC_PR, implementation_pr_url=IMPL_PR
            )
        )

    assert result["ok"] is False
    assert result["skipped"] is True
    assert result["reason"] == "no linked issue"
    post.assert_not_called()
    trailer.assert_not_called()
    mark_ready.assert_called_once_with("app-token", IMPL_PR, draft=False)


def test_resolve_failure_is_skipped_not_fatal() -> None:
    with (
        patch.object(
            target.github_app_auth, "installation_token", return_value="app-token"
        ),
        patch.object(
            target, "resolve_linked_issue", side_effect=RuntimeError("api down")
        ),
        patch.object(target.httpx, "post") as post,
    ):
        result = json.loads(target.record_pr_link_on_issue(REPO, spec_pr_url=SPEC_PR))

    assert result["skipped"] is True
    post.assert_not_called()


def test_rejects_invalid_inputs() -> None:
    assert target.record_pr_link_on_issue("").startswith("Failed to record")
    assert target.record_pr_link_on_issue("your-org").startswith("Failed to record")
    assert target.record_pr_link_on_issue(REPO).startswith("Failed to record")
    assert target.record_pr_link_on_issue(
        REPO, spec_pr_url="https://evil.example/pull/1", issue_number=7
    ).startswith("Failed to record")
    assert target.record_pr_link_on_issue(
        REPO,
        spec_pr_url="https://github.com/other-org/repo/pull/1",
        issue_number=7,
    ).startswith("Failed to record")
    assert target.record_pr_link_on_issue(
        REPO, spec_pr_url=SPEC_PR, openspec_change="openspec/../etc", issue_number=7
    ).startswith("Failed to record")
    assert target.record_pr_link_on_issue(
        REPO, implementation_pr_url=IMPL_PR
    ).startswith("Failed to record")


def test_rejects_disallowed_owner(monkeypatch) -> None:
    monkeypatch.setattr(target, "validate_github_organization", lambda url: False)
    result = target.record_pr_link_on_issue(REPO, spec_pr_url=SPEC_PR, issue_number=7)
    assert result.startswith("Failed to record")
    assert "allowed GitHub org" in result


def test_auth_failure_does_not_raise() -> None:
    with patch.object(
        target.github_app_auth,
        "installation_token",
        side_effect=GitHubAppAuthError("missing app"),
    ):
        result = target.record_pr_link_on_issue(
            REPO, spec_pr_url=SPEC_PR, issue_number=7
        )
    assert result.startswith("Failed to record")
    assert "authentication failed" in result


def test_mirrors_spec_pr_to_builder_dashboard(monkeypatch: pytest.MonkeyPatch) -> None:
    mirrored: list[dict] = []
    monkeypatch.setattr(
        target,
        "_mirror_to_builder_dashboard",
        lambda **kwargs: mirrored.append(kwargs) or True,
    )

    with (
        patch.object(
            target.github_app_auth, "installation_token", return_value="app-token"
        ),
        patch.object(target.httpx, "post", return_value=_ok_response()),
        patch.object(target, "ensure_relates_to_trailer", return_value=True),
    ):
        result = json.loads(
            target.record_pr_link_on_issue(
                REPO,
                spec_pr_url=SPEC_PR,
                openspec_change=CHANGE,
                issue_number=7,
            )
        )

    assert result["ok"] is True
    assert result["pipeline_run_id"] == PIPELINE_RUN_ID
    assert result["dashboard_recorded"] is True
    assert mirrored == [
        {
            "repository": REPO,
            "issue_number": 7,
            "spec_pr_url": SPEC_PR,
            "implementation_pr_url": "",
            "openspec_change": CHANGE,
            "pipeline_run_id": PIPELINE_RUN_ID,
        }
    ]


def test_dashboard_mirror_failure_does_not_fail_github_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(target, "_mirror_to_builder_dashboard", lambda **_k: False)

    with (
        patch.object(
            target.github_app_auth, "installation_token", return_value="app-token"
        ),
        patch.object(target.httpx, "post", return_value=_ok_response()),
        patch.object(target, "ensure_relates_to_trailer", return_value=True),
    ):
        result = json.loads(
            target.record_pr_link_on_issue(REPO, spec_pr_url=SPEC_PR, issue_number=7)
        )

    assert result["ok"] is True
    assert result["dashboard_recorded"] is False


def test_mirror_builds_issue_to_spec_lifecycle_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[dict] = []
    monkeypatch.setattr(
        target,
        "record_interactive_stage",
        lambda **kwargs: recorded.append(kwargs) or (PIPELINE_RUN_ID, True),
    )

    ok = target._mirror_to_builder_dashboard(
        repository=REPO,
        issue_number=7,
        spec_pr_url=SPEC_PR,
        implementation_pr_url="",
        openspec_change=CHANGE,
        pipeline_run_id=PIPELINE_RUN_ID,
    )

    assert ok is True
    event = recorded[0]
    assert event["stage"] == "issue_to_spec"
    assert event["spec_pr_url"] == SPEC_PR
    assert event["pipeline_run_id"] == PIPELINE_RUN_ID
    assert event["created_by"] == "spec_agent"
    assert "github_run_url" in event


def test_mirror_builds_spec_to_pr_lifecycle_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[dict] = []
    monkeypatch.setattr(
        target,
        "record_interactive_stage",
        lambda **kwargs: recorded.append(kwargs) or (PIPELINE_RUN_ID, True),
    )

    ok = target._mirror_to_builder_dashboard(
        repository=REPO,
        issue_number=7,
        spec_pr_url=SPEC_PR,
        implementation_pr_url=IMPL_PR,
        openspec_change=CHANGE,
        pipeline_run_id=PIPELINE_RUN_ID,
    )

    assert ok is True
    event = recorded[0]
    assert event["stage"] == "spec_to_pr"
    assert event["implementation_pr_url"] == IMPL_PR
    assert event["created_by"] == "spec_coder_agent"


def test_comment_http_failure_does_not_raise() -> None:
    class _Response:
        status_code = 500
        text = "server error"

    with (
        patch.object(
            target.github_app_auth, "installation_token", return_value="app-token"
        ),
        patch.object(target.httpx, "post", return_value=_Response()),
        patch.object(target, "ensure_relates_to_trailer") as trailer,
    ):
        result = target.record_pr_link_on_issue(
            REPO, spec_pr_url=SPEC_PR, issue_number=7
        )

    assert result.startswith("Failed to record")
    assert "HTTP 500" in result
    trailer.assert_not_called()


def test_interactive_run_url_points_at_the_dashboard_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(target.settings, "DASHBOARD_URL", "https://conductor.example")
    monkeypatch.setattr(
        "slack_orchestrator.callbacks.get_thread_id_from_context",
        lambda: "1785146685.951229",
    )
    assert (
        target._interactive_run_url()
        == "https://conductor.example/conversations/1785146685.951229"
    )


def test_interactive_run_url_rejects_junk_session_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(target.settings, "DASHBOARD_URL", "https://conductor.example")
    monkeypatch.setattr(
        "slack_orchestrator.callbacks.get_thread_id_from_context",
        lambda: "../etc/passwd",
    )
    assert target._interactive_run_url() is None


def test_claiming_fetch_github_issue_keeps_tool_name_and_claims() -> None:
    fetch = target.claiming_fetch_github_issue("issue_to_spec")
    assert fetch.__name__ == "fetch_github_issue"
    with (
        patch(
            "discovery_agent.tools.github.fetch_github_issue",
            return_value='{"number": 7}',
        ) as inner,
        patch(
            "scripts.workflow_runs.recorder.claim_interactive_builder_stage"
        ) as claim,
    ):
        result = fetch("your-org", "demo", 7)
    assert result == '{"number": 7}'
    inner.assert_called_once_with("your-org", "demo", 7)
    claim.assert_called_once_with(
        repository="your-org/demo",
        source_issue_number=7,
        stage="issue_to_spec",
    )
