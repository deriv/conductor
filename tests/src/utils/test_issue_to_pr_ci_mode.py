"""Tests for issue-to-PR CI mode helpers."""

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.utils.issue_to_pr_ci_mode import (  # noqa: E402
    ci_mode_operating_rules,
    is_ci_mode,
    issue_to_spec_ci_mode_operating_rules,
    spec_apply_ci_mode_operating_rules,
)


class TestIsCiMode:
    def test_false_when_unset(self) -> None:
        with patch.dict("os.environ", {}, clear=False):
            import os

            os.environ.pop("ISSUE_TO_PR_CI_MODE", None)
            assert not is_ci_mode()  # nosec

    def test_true_for_truthy_values(self) -> None:
        for val in ("true", "1", "yes", "on", "TRUE"):
            with patch.dict("os.environ", {"ISSUE_TO_PR_CI_MODE": val}):
                assert is_ci_mode()  # nosec

    def test_false_for_falsy_values(self) -> None:
        for val in ("false", "0", "", "off"):
            with patch.dict("os.environ", {"ISSUE_TO_PR_CI_MODE": val}):
                assert not is_ci_mode()  # nosec


class TestCiModeOperatingRules:
    def test_empty_when_not_ci_mode(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=False):
            assert ci_mode_operating_rules() == ""  # nosec

    def test_runner_drives_review_fix_loop(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=True):
            rules = ci_mode_operating_rules()
            assert "review-fix loop" in rules  # nosec
            assert "follow-up turns" in rules  # nosec
            assert "push_files" in rules  # nosec

    def test_contains_git_push_guidance(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=True):
            rules = ci_mode_operating_rules()
            assert "extraheader" in rules  # nosec
            assert "default_branch" in rules  # nosec

    def test_covers_no_refetch_and_closes_reference(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=True):
            rules = ci_mode_operating_rules()
            assert "fetch_github_issue" in rules  # nosec
            assert "trigger_issue_to_pr_ci" in rules  # nosec
            assert "Closes #<issue-number>" in rules  # nosec
            assert "Never fork the repository" in rules  # nosec
            assert "still goes through the OpenSpec lifecycle" in rules  # nosec

    def test_does_not_suspend_section_10(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=True):
            rules = ci_mode_operating_rules()
            assert "(inline review-fix loop)" not in rules  # nosec


class TestIssueToSpecCiModeOperatingRules:
    def test_empty_when_not_ci_mode(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=False):
            assert issue_to_spec_ci_mode_operating_rules() == ""  # nosec

    def test_covers_discovery_skip_and_grilling_exclusion(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=True):
            rules = issue_to_spec_ci_mode_operating_rules()
            assert "discovery questions" in rules  # nosec
            assert "SPEC_AGENT_INCLUDE_GRILLING_SKILL" in rules  # nosec

    def test_covers_propose_only_no_apply_no_fanout(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=True):
            rules = issue_to_spec_ci_mode_operating_rules()
            assert "Do NOT Apply product code" in rules  # nosec
            assert "fan `tasks.md` out to GitHub issues" in rules  # nosec

    def test_covers_pr_reference_not_close(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=True):
            rules = issue_to_spec_ci_mode_operating_rules()
            assert "never close" in rules  # nosec
            assert "draft" in rules  # nosec


class TestSpecApplyCiModeOperatingRules:
    def test_empty_when_not_ci_mode(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=False):
            assert spec_apply_ci_mode_operating_rules() == ""  # nosec

    def test_covers_apply_verify_sync_archive_role(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=True):
            rules = spec_apply_ci_mode_operating_rules()
            assert "Apply → Verify → Sync → Archive" in rules  # nosec
            assert "never create or recreate" in rules  # nosec

    def test_covers_pr_body_references_and_sync_archive_commands(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=True):
            rules = spec_apply_ci_mode_operating_rules()
            assert "/opsx:sync" in rules  # nosec
            assert "/opsx:archive" in rules  # nosec
            assert "source-spec references" in rules  # nosec
            assert "marks the" in rules and "ready" in rules  # nosec

    def test_covers_issue_closing_keyword_rule(self) -> None:
        with patch("src.utils.issue_to_pr_ci_mode.is_ci_mode", return_value=True):
            rules = spec_apply_ci_mode_operating_rules()
            assert "Do not use issue-closing keywords" in rules  # nosec
