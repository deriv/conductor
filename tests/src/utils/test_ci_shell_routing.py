"""Tests for shared hub CI shell routing."""

from __future__ import annotations

import src.tools.command_line_allowed_paths as allowed_cl
import src.tools.command_line_strict as strict_cl
import src.tools.github_write_allowed_paths as ghw
import src.utils.ci_shell_routing as csr


def test_is_hub_ci_mode_recognizes_all_workflow_flags(monkeypatch) -> None:
    for var in csr._HUB_CI_MODE_VARS:  # noqa: SLF001
        monkeypatch.delenv("ISSUE_TO_PR_CI_MODE", raising=False)
        monkeypatch.delenv("CODE_REVIEWER_CI_MODE", raising=False)
        monkeypatch.delenv("SECURITY_REVIEWER_CI_MODE", raising=False)
        monkeypatch.setenv(var, "true")
        assert csr.is_hub_ci_mode() is True  # nosec


def test_apply_ci_shell_routing_never_rebinds(monkeypatch) -> None:
    monkeypatch.setenv("ISSUE_TO_PR_CI_MODE", "true")

    original_allowed = allowed_cl.run_command
    original_ghw = ghw.run_command
    try:
        csr.apply_ci_shell_routing()
        assert allowed_cl.run_command is original_allowed  # nosec
        assert ghw.run_command is original_ghw  # nosec
        csr.apply_ci_shell_routing()
        assert allowed_cl.run_command is original_allowed  # nosec
    finally:
        allowed_cl.run_command = original_allowed
        ghw.run_command = original_ghw


def test_combine_tool_bundles_does_not_rebind_in_ci_mode(monkeypatch) -> None:
    monkeypatch.setenv("CODE_REVIEWER_CI_MODE", "true")

    original_allowed = allowed_cl.run_command
    try:
        from src.tools.bundles import combine_tool_bundles

        combine_tool_bundles([])
        assert allowed_cl.run_command is original_allowed  # nosec
    finally:
        allowed_cl.run_command = original_allowed


def test_github_review_uses_command_line_strict() -> None:
    """Review agents route git/gh through command_line_strict directly."""
    import src.tools.github_review as gr

    assert gr.run_command is strict_cl.run_command_blocking  # nosec
