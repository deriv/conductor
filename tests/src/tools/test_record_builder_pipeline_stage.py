"""Tests for record_builder_pipeline_stage."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from src.tools import record_builder_pipeline_stage as target

_ALLOW_ORG = patch.object(target, "validate_github_organization", return_value=True)

REPO = "your-org/your-app"
PIPELINE_RUN_ID = "11111111-1111-4111-8111-111111111111"
BUG = f"https://github.com/{REPO}/issues/88"


def test_records_verifier_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict] = []
    monkeypatch.setattr(
        target,
        "record_interactive_stage",
        lambda **kwargs: captured.append(kwargs) or (PIPELINE_RUN_ID, True),
    )
    monkeypatch.setattr(target, "validate_github_organization", lambda _url: True)

    result = json.loads(
        target.record_builder_pipeline_stage(
            REPO,
            7,
            stage="verifier",
            spec_pr_url=f"https://github.com/{REPO}/pull/12",
            implementation_pr_url=f"https://github.com/{REPO}/pull/34",
            artifact_urls=BUG,
            spec_match="mismatch",
            feature_implemented="no",
        )
    )

    assert result["ok"] is True
    assert result["stage"] == "verifier"
    assert result["pipeline_run_id"] == PIPELINE_RUN_ID
    assert captured[0]["stage"] == "verifier"
    assert captured[0]["source_issue_number"] == 7
    assert captured[0]["artifact_urls"] == [BUG]
    assert captured[0]["dispatch_inputs"]["spec_match"] == "MISMATCH"
    assert captured[0]["dispatch_inputs"]["feature_implemented"] == "NO"
    assert captured[0]["created_by"] == "web_quality_verify"


def test_rejects_invalid_stage() -> None:
    result = target.record_builder_pipeline_stage(REPO, 7, stage="issue_to_spec")
    assert result.startswith("Failed to record")


def test_rejects_non_positive_issue() -> None:
    result = target.record_builder_pipeline_stage(REPO, 0, stage="verifier")
    assert result.startswith("Failed to record")


def test_rejects_disallowed_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(target, "validate_github_organization", lambda _url: False)
    result = target.record_builder_pipeline_stage(REPO, 7)
    assert "allowed GitHub org" in result


def test_rejects_invalid_verdicts() -> None:
    with _ALLOW_ORG:
        assert "spec_match" in target.record_builder_pipeline_stage(
            REPO, 7, spec_match="unknown"
        )
        assert "feature_implemented" in target.record_builder_pipeline_stage(
            REPO, 7, feature_implemented="maybe"
        )
