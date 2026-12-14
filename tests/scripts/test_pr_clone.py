"""Tests for the shared PR-head clone helper."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.pr_clone import clone_pr_head

_TOKEN = "ghp_supersecrettoken"


def test_clone_pr_head_success_returns_empty_string() -> None:
    with patch("scripts.pr_clone.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
        err = clone_pr_head(
            token=_TOKEN, repository="owner/repo", pr_number=42, dest_dir="/tmp/x"
        )
    assert err == ""  # nosec
    # clone, fetch, checkout
    assert mock_run.call_count == 3  # nosec
    fetch_call = mock_run.call_args_list[1].args[0]
    assert fetch_call == ["git", "fetch", "--depth=1", "origin", "pull/42/head"]  # nosec


def test_clone_pr_head_never_puts_token_in_argv() -> None:
    """The token must never appear in any subprocess argv (visible via `ps`)."""
    with patch("scripts.pr_clone.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
        clone_pr_head(
            token=_TOKEN, repository="owner/repo", pr_number=42, dest_dir="/tmp/x"
        )
    for call in mock_run.call_args_list:
        argv = call.args[0]
        assert all(_TOKEN not in str(arg) for arg in argv)  # nosec
    clone_call = mock_run.call_args_list[0].args[0]
    assert clone_call[-2] == "https://github.com/owner/repo.git"  # nosec — no credentials in URL


def test_clone_pr_head_passes_token_via_askpass_env() -> None:
    """The token must flow through GIT_ASKPASS env, not the clone URL."""
    with patch("scripts.pr_clone.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
        clone_pr_head(
            token=_TOKEN, repository="owner/repo", pr_number=42, dest_dir="/tmp/x"
        )
    for call in mock_run.call_args_list:
        env = call.kwargs["env"]
        assert env["GIT_ASKPASS_TOKEN"] == _TOKEN  # nosec
        assert Path(env["GIT_ASKPASS"]).exists() is False  # nosec — cleaned up after use


def test_clone_pr_head_scrubs_token_from_error() -> None:
    exc = subprocess.CalledProcessError(
        returncode=128,
        cmd=[
            "git",
            "clone",
            "--depth=1",
            "--no-checkout",
            "https://github.com/owner/repo.git",
            "/tmp/x",
        ],
        output="",
        stderr=f"fatal: Authentication failed for token {_TOKEN}",
    )
    with patch("scripts.pr_clone.subprocess.run", side_effect=exc):
        err = clone_pr_head(
            token=_TOKEN, repository="owner/repo", pr_number=42, dest_dir="/tmp/x"
        )
    assert err  # nosec — an error message was returned
    assert _TOKEN not in err  # nosec — token must never leak into the returned message
    assert "***" in err  # nosec


def test_clone_pr_head_handles_timeout() -> None:
    with patch(
        "scripts.pr_clone.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="git", timeout=120),
    ):
        err = clone_pr_head(
            token=_TOKEN, repository="owner/repo", pr_number=42, dest_dir="/tmp/x"
        )
    assert "timed out" in err  # nosec
