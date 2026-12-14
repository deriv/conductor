"""Unit tests for the verifier issue<->PR link contract."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from scripts.issue_to_pr.verifier_links import (
    BLOCK_MARKER,
    VerifierLinks,
    build_links_block,
    change_root_from_file_list,
    ensure_relates_to_trailer,
    linked_issue_from_body,
    parse_links_block,
    parse_links_blocks,
)

SPEC_PR = "https://github.com/owner/repo/pull/12"
IMPL_PR = "https://github.com/owner/repo/pull/34"
CHANGE = "openspec/changes/my-change"


def test_build_then_parse_round_trips() -> None:
    block = build_links_block(
        spec_pr=SPEC_PR, implementation_pr=IMPL_PR, openspec_change=CHANGE
    )
    links = parse_links_block(block)
    assert links.spec_pr == SPEC_PR
    assert links.implementation_pr == IMPL_PR
    assert links.openspec_change == CHANGE


def test_block_is_an_html_comment_so_it_stays_invisible() -> None:
    block = build_links_block(spec_pr=SPEC_PR)
    assert block.startswith("<!--")
    assert block.endswith("-->")
    assert BLOCK_MARKER in block


def test_build_skips_empty_fields_and_returns_empty_when_nothing_to_record() -> None:
    assert build_links_block(spec_pr=SPEC_PR, openspec_change="") == build_links_block(
        spec_pr=SPEC_PR
    )
    assert build_links_block() == ""
    assert build_links_block(spec_pr="", implementation_pr=None) == ""


def test_build_rejects_unknown_field() -> None:
    with pytest.raises(ValueError, match="spec_url"):
        build_links_block(spec_url=SPEC_PR)


def test_parse_ignores_surrounding_prose_and_unknown_keys() -> None:
    comment = (
        "**Conductor Issue-to-Spec** — completed\n\n"
        f"Spec proposal pull request: {SPEC_PR}\n\n"
        f"<!-- {BLOCK_MARKER} v1\n"
        f"spec_pr: {SPEC_PR}\n"
        "future_field: something\n"
        "-->\n"
    )
    links = parse_links_block(comment)
    assert links.spec_pr == SPEC_PR
    assert links.implementation_pr == ""


def test_pipeline_run_id_round_trips() -> None:
    block = build_links_block(
        spec_pr=SPEC_PR,
        pipeline_run_id="11111111-1111-4111-8111-111111111111",
    )
    links = parse_links_block(block)
    assert links.pipeline_run_id == "11111111-1111-4111-8111-111111111111"
    assert links.spec_pr == SPEC_PR


def test_parse_returns_empty_for_missing_or_blank_text() -> None:
    assert parse_links_block(None) == VerifierLinks()
    assert parse_links_block("no block here") == VerifierLinks()


def test_partial_blocks_merge_across_comments_with_newest_winning() -> None:
    """Issue-to-Spec and Spec-to-PR each append their own partial block."""
    spec_comment = build_links_block(spec_pr=SPEC_PR, openspec_change=CHANGE)
    impl_comment = build_links_block(implementation_pr=IMPL_PR)
    superseding = build_links_block(spec_pr="https://github.com/owner/repo/pull/99")

    links = parse_links_blocks([None, spec_comment, impl_comment, superseding])

    assert links.spec_pr == "https://github.com/owner/repo/pull/99"
    assert links.implementation_pr == IMPL_PR
    assert links.openspec_change == CHANGE


def test_linked_issue_prefers_marker_block_over_prose() -> None:
    body = "Relates to #7\n\n" + build_links_block(source_issue="42")
    assert linked_issue_from_body(body) == 42


def test_linked_issue_falls_back_to_relates_to_prose() -> None:
    assert linked_issue_from_body("Spec delta.\n\nRelates to #42\n") == 42


def test_linked_issue_accepts_other_closing_keywords() -> None:
    assert linked_issue_from_body("Closes #8") == 8
    assert linked_issue_from_body("Fixes #9") == 9


def test_linked_issue_ignores_a_bare_number_and_missing_reference() -> None:
    assert linked_issue_from_body("See #42 for background") is None
    assert linked_issue_from_body("") is None


def _pr_client(body: str, *, merged: bool = False) -> MagicMock:
    client = MagicMock()
    get_resp = MagicMock()
    get_resp.json.return_value = {"body": body, "merged": merged, "state": "open"}
    client.get.return_value = get_resp
    client.patch.return_value = MagicMock()
    return client


def _patched_body(client: MagicMock) -> str:
    return str(client.patch.call_args.kwargs["json"]["body"])


def test_ensure_relates_rewrites_closes_so_merge_cannot_close_the_issue() -> None:
    client = _pr_client("OpenSpec proposal.\n\nCloses #7\n")
    assert ensure_relates_to_trailer("t", "owner/repo", 12, 7, client=client) is True
    body = _patched_body(client)
    assert "Closes #7" not in body
    assert "Relates to #7" in body
    assert BLOCK_MARKER in body


def test_ensure_relates_strips_fixes_even_when_relates_already_present() -> None:
    existing = (
        "OpenSpec proposal.\n\nRelates to #7\n\nFixes #7\n\n"
        + build_links_block(source_issue="7")
    )
    client = _pr_client(existing)
    assert ensure_relates_to_trailer("t", "owner/repo", 12, 7, client=client) is True
    body = _patched_body(client)
    assert "Fixes #7" not in body
    assert "Relates to #7" in body


def test_ensure_relates_leaves_closing_keyword_for_a_different_issue() -> None:
    client = _pr_client("Follow-up after #7.\n\nCloses #99\n")
    ensure_relates_to_trailer("t", "owner/repo", 12, 7, client=client)
    body = _patched_body(client)
    assert "Closes #99" in body
    assert "Relates to #7" in body


def test_ensure_relates_closes_the_issue_once_the_pr_is_the_implementation() -> None:
    """Spec-to-PR implements on the spec PR's own branch, so merging it must close."""
    client = _pr_client("OpenSpec proposal.\n\nRelates to #7\n")
    links = VerifierLinks(
        implementation_pr="https://github.com/owner/repo/pull/12",
        spec_pr="https://github.com/owner/repo/pull/12",
    )
    assert (
        ensure_relates_to_trailer("t", "owner/repo", 12, 7, links=links, client=client)
        is True
    )
    body = _patched_body(client)
    assert "Closes #7" in body
    assert "Relates to #7" not in body


def test_ensure_relates_appends_closes_when_body_had_no_relates() -> None:
    client = _pr_client("OpenSpec proposal.\n")
    links = VerifierLinks(implementation_pr="https://github.com/owner/repo/pull/12")
    ensure_relates_to_trailer("t", "owner/repo", 12, 7, links=links, client=client)
    body = _patched_body(client)
    assert "Closes #7" in body


def test_ensure_relates_closes_the_issue_directly_when_the_pr_already_merged() -> None:
    """A fast merge lands before Spec-to-PR patches `Closes #N`, which GitHub ignores."""
    client = _pr_client("OpenSpec proposal.\n\nRelates to #7\n", merged=True)
    links = VerifierLinks(implementation_pr="https://github.com/owner/repo/pull/12")
    assert (
        ensure_relates_to_trailer("t", "owner/repo", 12, 7, links=links, client=client)
        is True
    )
    assert client.patch.call_args.args[0].endswith("/repos/owner/repo/issues/7")
    assert client.patch.call_args.kwargs["json"] == {
        "state": "closed",
        "state_reason": "completed",
    }


def test_ensure_relates_leaves_an_already_closed_issue_alone() -> None:
    settled = "OpenSpec proposal.\n\nCloses #7\n\n" + build_links_block(
        source_issue="7"
    )
    client = _pr_client(settled, merged=True)
    client.get.return_value.json.return_value["state"] = "closed"
    links = VerifierLinks(implementation_pr="https://github.com/owner/repo/pull/12")
    ensure_relates_to_trailer("t", "owner/repo", 12, 7, links=links, client=client)
    client.patch.assert_not_called()


def test_ensure_relates_keeps_stripping_for_a_different_implementation_pr() -> None:
    client = _pr_client("OpenSpec proposal.\n\nCloses #7\n")
    links = VerifierLinks(implementation_pr="https://github.com/owner/repo/pull/34")
    ensure_relates_to_trailer("t", "owner/repo", 12, 7, links=links, client=client)
    body = _patched_body(client)
    assert "Closes #7" not in body
    assert "Relates to #7" in body


def test_change_root_from_change_artifacts() -> None:
    assert (
        change_root_from_file_list(
            [
                "openspec/changes/my-change/proposal.md",
                "openspec/changes/my-change/tasks.md",
            ]
        )
        == CHANGE
    )


def test_change_root_from_capability_delta() -> None:
    assert (
        change_root_from_file_list(
            ["openspec/changes/my-change/specs/my-capability/spec.md"]
        )
        == CHANGE
    )


def test_change_root_handles_archived_changes() -> None:
    assert (
        change_root_from_file_list(["openspec/changes/archive/my-change/proposal.md"])
        == "openspec/changes/archive/my-change"
    )


def test_change_root_ignores_non_openspec_files() -> None:
    assert change_root_from_file_list(["src/app/page.tsx", "README.md"]) is None


def test_change_root_is_none_when_ambiguous() -> None:
    """Two changes in one PR: guessing would silently verify the wrong one."""
    assert (
        change_root_from_file_list(
            [
                "openspec/changes/change-a/proposal.md",
                "openspec/changes/change-b/proposal.md",
            ]
        )
        is None
    )
