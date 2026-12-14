"""Tests for the deterministic, code-driven review-fix loop."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

from scripts.issue_to_pr.review_loop import (
    Finding,
    actionable_findings,
    parse_review_findings,
    run_local_security_scanners,
    run_review_fix_loop,
)

_HIGH = Finding(severity="HIGH", location="a.py:1", issue="x", fix="y")


def test_parse_review_findings_plain_json() -> None:
    text = '[{"severity": "high", "location": "a.py:3", "issue": "i", "fix": "f"}]'
    findings = parse_review_findings(text)
    assert len(findings) == 1  # nosec
    assert findings[0].severity == "HIGH"  # nosec — normalized to upper-case


def test_parse_review_findings_with_code_fence_and_prose() -> None:
    text = 'Here is the review:\n```json\n[{"severity": "LOW", "issue": "nit"}]\n```'
    findings = parse_review_findings(text)
    assert len(findings) == 1  # nosec
    assert findings[0].severity == "LOW"  # nosec


def test_parse_review_findings_garbage_returns_empty() -> None:
    assert parse_review_findings("not json at all") == []  # nosec
    assert parse_review_findings("") == []  # nosec


def test_actionable_findings_excludes_low() -> None:
    findings = [
        Finding("CRITICAL", "", "", ""),
        Finding("MEDIUM", "", "", ""),
        Finding("LOW", "", "", ""),
    ]
    assert len(actionable_findings(findings)) == 2  # nosec — CRITICAL + MEDIUM only


async def _run(
    review_side_effect,
    *,
    max_cycles: int,
    security_review_side_effect=None,
    security_enabled: bool = False,
):
    fix_turn = AsyncMock(return_value="fixed")
    review = AsyncMock(side_effect=review_side_effect)
    sec_review = AsyncMock(
        side_effect=security_review_side_effect or [[] for _ in range(10)]
    )
    with patch("scripts.issue_to_pr.review_loop.settings") as mock_settings:
        mock_settings.ISSUE_TO_PR_SECURITY_REVIEW_ENABLED = security_enabled
        summary = await run_review_fix_loop(
            repository="o/r",
            issue_number=1,
            pr_url="https://github.com/o/r/pull/5",
            pr_number=5,
            model="m",
            temperature=0.0,
            max_cycles=max_cycles,
            run_fix_turn=fix_turn,
            fetch_diff=MagicMock(return_value="some diff"),
            review=review,
            security_review=sec_review,
        )
    return summary, fix_turn, review, sec_review


@pytest.mark.asyncio
async def test_clean_first_pass_runs_no_fix() -> None:
    """A clean first review means zero fix turns."""
    summary, fix_turn, review, _ = await _run([[]], max_cycles=5)
    fix_turn.assert_not_awaited()  # nosec
    assert review.await_count == 1  # nosec
    assert "1 cycle(s) run" in summary  # nosec
    assert "clean" in summary  # nosec


@pytest.mark.asyncio
async def test_fix_then_clean_runs_one_fix() -> None:
    """Findings on cycle 1, clean on cycle 2 → exactly one fix turn."""
    summary, fix_turn, review, _ = await _run([[_HIGH], []], max_cycles=5)
    assert fix_turn.await_count == 1  # nosec
    assert review.await_count == 2  # nosec
    assert "2 cycle(s) run" in summary  # nosec
    assert "clean" in summary  # nosec


@pytest.mark.asyncio
async def test_exhausts_cycles_reports_remaining() -> None:
    """Persistent findings exhaust the budget and are reported as remaining.

    Deterministic loop: fixes are attempted every cycle regardless of the model
    choosing to continue, then a confirming review reports what is left.
    """
    summary, fix_turn, review, _ = await _run([[_HIGH]] * 4, max_cycles=2)
    assert fix_turn.await_count == 2  # nosec — one per cycle, not model-dependent
    # 2 in-loop reviews + 1 confirming review after the budget is exhausted.
    assert review.await_count == 3  # nosec
    assert "Remaining findings" in summary  # nosec
    assert "finding(s) remain" in summary  # nosec


# ---------------------------------------------------------------------------
# Security pass integration
# ---------------------------------------------------------------------------

_CRITICAL_SEC = Finding(
    severity="CRITICAL",
    location="auth.py:12",
    issue="SQL injection",
    fix="parameterize",
)


@pytest.mark.asyncio
async def test_security_pass_disabled_by_default() -> None:
    """When ISSUE_TO_PR_SECURITY_REVIEW_ENABLED=False, security review is not called."""
    summary, fix_turn, _, sec_review = await _run(
        [[]], max_cycles=5, security_enabled=False
    )
    sec_review.assert_not_awaited()  # nosec


@pytest.mark.asyncio
async def test_security_pass_runs_when_enabled() -> None:
    """When ISSUE_TO_PR_SECURITY_REVIEW_ENABLED=True, security_review is called each cycle."""
    summary, fix_turn, review, sec_review = await _run(
        [[], []],
        max_cycles=5,
        security_review_side_effect=[[], []],
        security_enabled=True,
    )
    assert sec_review.await_count >= 1  # nosec


@pytest.mark.asyncio
async def test_security_findings_merged_and_trigger_fix() -> None:
    """Security CRITICAL findings (code review clean) must trigger a fix turn."""
    summary, fix_turn, review, sec_review = await _run(
        # Code review: clean every cycle
        [[], []],
        max_cycles=5,
        # Security review: CRITICAL on cycle 1, clean on cycle 2
        security_review_side_effect=[[_CRITICAL_SEC], []],
        security_enabled=True,
    )
    assert fix_turn.await_count == 1  # nosec — security finding triggered a fix
    assert "clean" in summary  # nosec — clean after fix


# ---------------------------------------------------------------------------
# pre_scan_summary injection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pre_scan_summary_injected_into_security_review() -> None:
    """pre_scan_summary must be prepended to the diff passed to security_review."""
    captured_diffs: list[str] = []

    async def capturing_sec_review(
        diff: str, *, model: str, temperature: float
    ) -> list:
        captured_diffs.append(diff)
        return []

    fix_turn = AsyncMock(return_value="fixed")
    with patch("scripts.issue_to_pr.review_loop.settings") as mock_settings:
        mock_settings.ISSUE_TO_PR_SECURITY_REVIEW_ENABLED = True
        await run_review_fix_loop(
            repository="o/r",
            issue_number=1,
            pr_url="https://github.com/o/r/pull/5",
            pr_number=5,
            model="m",
            temperature=0.0,
            max_cycles=1,
            run_fix_turn=fix_turn,
            fetch_diff=MagicMock(return_value="some diff"),
            review=AsyncMock(side_effect=[[]]),
            security_review=capturing_sec_review,
            pre_scan_summary="semgrep: no findings",
        )

    assert len(captured_diffs) == 1  # nosec
    assert "semgrep: no findings" in captured_diffs[0]  # nosec
    assert "some diff" in captured_diffs[0]  # nosec


@pytest.mark.asyncio
async def test_pre_scan_summary_only_injected_on_first_cycle() -> None:
    """A stale scanner snapshot must not be reattached to later cycles' diffs."""
    captured_diffs: list[str] = []

    async def capturing_sec_review(
        diff: str, *, model: str, temperature: float
    ) -> list:
        captured_diffs.append(diff)
        return []

    fix_turn = AsyncMock(return_value="fixed")
    with patch("scripts.issue_to_pr.review_loop.settings") as mock_settings:
        mock_settings.ISSUE_TO_PR_SECURITY_REVIEW_ENABLED = True
        await run_review_fix_loop(
            repository="o/r",
            issue_number=1,
            pr_url="https://github.com/o/r/pull/5",
            pr_number=5,
            model="m",
            temperature=0.0,
            max_cycles=2,
            run_fix_turn=fix_turn,
            fetch_diff=MagicMock(return_value="some diff"),
            # Cycle 1 has a finding (triggers a fix + cycle 2); cycle 2 is clean.
            review=AsyncMock(side_effect=[[_HIGH], []]),
            security_review=capturing_sec_review,
            pre_scan_summary="semgrep: no findings",
        )

    assert len(captured_diffs) == 2  # nosec — security_review called each cycle
    assert "semgrep: no findings" in captured_diffs[0]  # nosec — injected on cycle 1
    assert "semgrep: no findings" not in captured_diffs[1]  # nosec — not reattached on cycle 2
    assert captured_diffs[1] == "some diff"  # nosec — raw diff on later cycles


@pytest.mark.asyncio
async def test_pre_scan_summary_capped_before_injection() -> None:
    """An oversized scanner summary must be truncated, not blow the diff budget."""
    from scripts.issue_to_pr.review_loop import _MAX_PRE_SCAN_SUMMARY_CHARS

    captured_diffs: list[str] = []
    huge_summary = "x" * (_MAX_PRE_SCAN_SUMMARY_CHARS * 2)

    async def capturing_sec_review(
        diff: str, *, model: str, temperature: float
    ) -> list:
        captured_diffs.append(diff)
        return []

    fix_turn = AsyncMock(return_value="fixed")
    with patch("scripts.issue_to_pr.review_loop.settings") as mock_settings:
        mock_settings.ISSUE_TO_PR_SECURITY_REVIEW_ENABLED = True
        await run_review_fix_loop(
            repository="o/r",
            issue_number=1,
            pr_url="https://github.com/o/r/pull/5",
            pr_number=5,
            model="m",
            temperature=0.0,
            max_cycles=1,
            run_fix_turn=fix_turn,
            fetch_diff=MagicMock(return_value="some diff"),
            review=AsyncMock(side_effect=[[]]),
            security_review=capturing_sec_review,
            pre_scan_summary=huge_summary,
        )

    assert len(captured_diffs) == 1  # nosec
    assert len(captured_diffs[0]) < len(huge_summary)  # nosec — summary was capped
    assert "some diff" in captured_diffs[0]  # nosec — diff still present


@pytest.mark.asyncio
async def test_pre_scan_summary_ignored_when_security_disabled() -> None:
    """pre_scan_summary must have no effect when security review is disabled."""
    captured_diffs: list[str] = []

    async def capturing_sec_review(
        diff: str, *, model: str, temperature: float
    ) -> list:
        captured_diffs.append(diff)
        return []

    fix_turn = AsyncMock(return_value="fixed")
    with patch("scripts.issue_to_pr.review_loop.settings") as mock_settings:
        mock_settings.ISSUE_TO_PR_SECURITY_REVIEW_ENABLED = False
        await run_review_fix_loop(
            repository="o/r",
            issue_number=1,
            pr_url="https://github.com/o/r/pull/5",
            pr_number=5,
            model="m",
            temperature=0.0,
            max_cycles=1,
            run_fix_turn=fix_turn,
            fetch_diff=MagicMock(return_value="some diff"),
            review=AsyncMock(side_effect=[[]]),
            security_review=capturing_sec_review,
            pre_scan_summary="semgrep: secret found",
        )

    assert captured_diffs == []  # nosec — security_review never called


# ---------------------------------------------------------------------------
# run_local_security_scanners — graceful degradation
# ---------------------------------------------------------------------------


def test_run_local_security_scanners_degrades_when_binaries_absent(tmp_path):
    """run_local_security_scanners must not raise when all scanner binaries are missing."""
    # Patch subprocess.run to raise FileNotFoundError for every binary call
    import subprocess as _sp
    from unittest.mock import patch as _patch

    def _raise(*args, **kwargs):
        raise FileNotFoundError("binary not found")

    with _patch.object(_sp, "run", side_effect=_raise):
        result = run_local_security_scanners(str(tmp_path))
    assert isinstance(result, str)  # nosec — must return a string, not raise
    assert "not found" in result.lower() or "skipping" in result.lower()  # nosec
