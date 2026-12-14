"""Tests for the Code Reviewer clone validation script."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scripts.review import validate_code_review_clone as target_module


def test_validate_clone_calls_clone_repository_with_plain_slug_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleanup_calls: list[str] = []

    github_tools = SimpleNamespace(
        clone_repository=MagicMock(return_value="/tmp/repo"),
        cleanup_repository=MagicMock(
            side_effect=lambda path: cleanup_calls.append(path) or "ok"
        ),
    )

    monkeypatch.setattr(
        target_module,
        "create_review_github_tools",
        lambda _validator: github_tools,
    )
    monkeypatch.setattr(
        target_module,
        "create_code_reviewer_access_validator",
        lambda: MagicMock(),
    )

    repo_path = target_module.validate_clone("your-org/conductor", "qa")

    assert repo_path == "/tmp/repo"  # nosec
    github_tools.clone_repository.assert_called_once_with(
        "your-org/conductor",
        branch="qa",
        depth=1,
    )
    assert cleanup_calls == ["/tmp/repo"]  # nosec


def test_validate_clone_raises_on_clone_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github_tools = SimpleNamespace(
        clone_repository=MagicMock(return_value="Failed to clone repository: boom"),
        cleanup_repository=MagicMock(),
    )

    monkeypatch.setattr(
        target_module,
        "create_review_github_tools",
        lambda _validator: github_tools,
    )
    monkeypatch.setattr(
        target_module,
        "create_code_reviewer_access_validator",
        lambda: MagicMock(),
    )

    with pytest.raises(RuntimeError, match="Failed to clone repository"):
        target_module.validate_clone("your-org/conductor", "qa")

    github_tools.cleanup_repository.assert_not_called()


def test_validate_git_clone_mints_app_token_without_putting_it_in_argv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []
    envs: list[dict[str, str] | None] = []

    def fake_run_checked(
        command: list[str],
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> str:
        calls.append(command)
        envs.append(env)
        return "ok"

    monkeypatch.setattr(target_module, "_run_checked", fake_run_checked)
    monkeypatch.setattr(
        target_module.github_app_auth,
        "installation_token",
        MagicMock(return_value="minted-token"),
    )

    repo_path = target_module.validate_git_clone(
        "your-org/conductor",
        "qa",
        tmp_path,
        depth=1,
    )

    assert repo_path == str(tmp_path / "conductor")  # nosec
    target_module.github_app_auth.installation_token.assert_called_once_with("your-org")
    assert calls == [
        [
            "git",
            "-c",
            "credential.helper=",
            "clone",
            "--depth",
            "1",
            "--branch",
            "qa",
            "--single-branch",
            "https://github.com/your-org/conductor.git",
            str(tmp_path / "conductor"),
        ]
    ]  # nosec
    assert "minted-token" not in " ".join(calls[0])  # nosec
    assert envs[0] is not None  # nosec
    assert envs[0]["GIT_ASKPASS_TOKEN"] == "minted-token"  # nosec
    assert Path(envs[0]["GIT_ASKPASS"]).exists() is False  # nosec


def test_run_checked_redacts_token_urls_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Result:
        returncode = 128
        stderr = "clone failed"
        stdout = ""

    monkeypatch.setattr(
        target_module.subprocess,
        "run",
        lambda *args, **kwargs: _Result(),
    )

    with pytest.raises(RuntimeError) as exc_info:
        target_module._run_checked(
            [
                "git",
                "clone",
                "https://x-access-token:secret-token@github.com/your-org/repo.git",
            ]
        )

    message = str(exc_info.value)
    assert "secret-token" not in message  # nosec
    assert "x-access-token:<redacted>@github.com" in message  # nosec


def test_main_returns_1_when_app_is_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        target_module.github_app_auth, "is_app_configured", lambda: False
    )
    monkeypatch.setattr(
        target_module,
        "parse_args",
        lambda: SimpleNamespace(
            repository="your-org/conductor",
            branch="qa",
            depth=1,
        ),
    )

    assert target_module.main() == 1  # nosec
