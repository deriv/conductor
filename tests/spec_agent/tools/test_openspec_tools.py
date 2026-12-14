"""Tests for spec_agent OpenSpec lifecycle tools."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from spec_agent.tools import openspec_tools
from src.utils.routed_command import RoutedCommandResult
from tests.conftest import restore_attrs, wrap_async_attrs

_OPENSPEC_TOOLS = (
    "openspec_init_project",
    "openspec_list_changes",
    "openspec_create_change",
    "openspec_get_status",
    "openspec_get_instructions",
    "openspec_get_apply_instructions",
    "openspec_validate_item",
    "_run_openspec",
    "_ensure_existing_directory",
    "_resolve_project_path",
)


@pytest.fixture(autouse=True)
def _drive_openspec_tools():
    originals = wrap_async_attrs(openspec_tools, *_OPENSPEC_TOOLS)
    yield
    restore_attrs(openspec_tools, originals)


def _routed_result(
    stdout: str = "{}",
    stderr: str = "",
    returncode: int = 0,
) -> RoutedCommandResult:
    return RoutedCommandResult(stdout=stdout, stderr=stderr, returncode=returncode)


def _patch_run_routed_command(
    monkeypatch: pytest.MonkeyPatch,
    *,
    return_value: RoutedCommandResult | None = None,
    side_effect=None,
) -> Mock:
    run_mock = Mock(return_value=return_value, side_effect=side_effect)
    monkeypatch.setattr(openspec_tools, "run_routed_command", run_mock)
    return run_mock


def test_openspec_get_status_constructs_valid_json_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Status lookup should use a fixed argv list and parse JSON output."""
    run_mock = _patch_run_routed_command(
        monkeypatch,
        return_value=_routed_result(
            stdout=json.dumps({"changeName": "replace-spec-agent"})
        ),
    )

    result = openspec_tools.openspec_get_status(
        project_path=str(tmp_path),
        change_name="replace-spec-agent",
    )

    assert result["ok"] is True
    assert result["data"] == {"changeName": "replace-spec-agent"}
    run_mock.assert_called_once()
    command = run_mock.call_args.args[0]
    assert command == [
        "openspec",
        "status",
        "--change",
        "replace-spec-agent",
        "--json",
    ]


def test_openspec_get_status_uses_validated_project_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Lifecycle commands should be able to run in a validated project directory."""
    run_mock = _patch_run_routed_command(
        monkeypatch,
        return_value=_routed_result(stdout=json.dumps({"changes": []})),
    )

    result = openspec_tools.openspec_get_status(project_path=str(tmp_path))

    assert result["ok"] is True
    assert run_mock.call_args.kwargs["working_directory"] == str(tmp_path.resolve())


def test_openspec_get_status_rejects_missing_project_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Missing project paths should be rejected before subprocess execution."""
    run_mock = _patch_run_routed_command(monkeypatch)

    result = openspec_tools.openspec_get_status(
        project_path=str(tmp_path / "missing-project")
    )

    assert result["ok"] is False
    assert "existing directory" in result["error"]
    run_mock.assert_not_called()


def test_openspec_init_project_accepts_executor_hosted_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Dirs that exist only on the code-executor must pass the pre-flight check.

    Mirrors production: create_directory remaps /tmp into the session workspace
    volume, so Path.exists() on conductor-server is False while executor_path_info
    reports an existing directory.
    """
    monkeypatch.setattr(openspec_tools, "check_write_access", Mock())
    missing_local = tmp_path / "executor-only-project"
    assert not missing_local.exists()
    monkeypatch.setattr(
        openspec_tools,
        "executor_path_info",
        Mock(
            return_value={
                "name": missing_local.name,
                "is_dir": True,
                "size": 0,
            }
        ),
    )
    run_mock = _patch_run_routed_command(
        monkeypatch, return_value=_routed_result(stdout="initialized")
    )

    result = openspec_tools.openspec_init_project(str(missing_local), tools="pi")

    assert result["ok"] is True
    assert run_mock.call_args.kwargs["working_directory"] == str(
        missing_local.resolve()
    )


def test_openspec_init_project_rejects_executor_hosted_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """An executor-hosted file must not be accepted as a project directory."""
    monkeypatch.setattr(openspec_tools, "check_write_access", Mock())
    missing_local = tmp_path / "executor-only-file"
    monkeypatch.setattr(
        openspec_tools,
        "executor_path_info",
        Mock(return_value={"name": missing_local.name, "is_dir": False, "size": 1}),
    )
    run_mock = _patch_run_routed_command(monkeypatch)

    result = openspec_tools.openspec_init_project(str(missing_local), tools="pi")

    assert result["ok"] is False
    assert "must point to a directory" in result["error"]
    run_mock.assert_not_called()


def test_openspec_get_status_rejects_app_repo_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec tools must not fall back to the application repository."""
    run_mock = _patch_run_routed_command(monkeypatch)

    result = openspec_tools.openspec_get_status(
        project_path=str(openspec_tools._REPO_ROOT)
    )

    assert result["ok"] is False
    assert "must not be the application repo" in result["error"]
    run_mock.assert_not_called()


def test_openspec_get_status_requires_project_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec tools require an explicit project path."""
    run_mock = _patch_run_routed_command(monkeypatch)

    result = openspec_tools._run_openspec(["openspec", "status", "--json"])

    assert result["ok"] is False
    assert "project_path is required" in result["error"]
    run_mock.assert_not_called()


def test_openspec_init_project_runs_in_target_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """OpenSpec init should target the requested validated directory."""
    monkeypatch.setattr(openspec_tools, "check_write_access", Mock())
    run_mock = _patch_run_routed_command(
        monkeypatch, return_value=_routed_result(stdout="initialized")
    )

    result = openspec_tools.openspec_init_project(str(tmp_path), tools="pi")

    assert result["ok"] is True
    assert run_mock.call_args.args[0] == ["openspec", "init", ".", "--tools", "pi"]
    assert run_mock.call_args.kwargs["working_directory"] == str(tmp_path.resolve())


def test_openspec_init_project_rejects_unsupported_tools(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Init should allow only a narrow tools option set."""
    monkeypatch.setattr(openspec_tools, "check_write_access", Mock())
    run_mock = _patch_run_routed_command(monkeypatch)

    result = openspec_tools.openspec_init_project(str(tmp_path), tools="cursor")

    assert result["ok"] is False
    assert "tools" in result["error"]
    run_mock.assert_not_called()


def test_openspec_get_instructions_rejects_unsafe_artifact_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Unsafe artifact IDs should be rejected before subprocess execution."""
    run_mock = _patch_run_routed_command(monkeypatch)

    result = openspec_tools.openspec_get_instructions(
        "proposal;rm",
        "replace-spec-agent",
        str(tmp_path),
    )

    assert result["ok"] is False
    assert "artifact_id" in result["error"]
    run_mock.assert_not_called()


def test_openspec_create_change_rejects_path_traversal_before_write_check(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Change names with traversal-looking input should never reach subprocess."""
    write_check = Mock()
    run_mock = _patch_run_routed_command(monkeypatch)
    monkeypatch.setattr(openspec_tools, "check_write_access", write_check)

    result = openspec_tools.openspec_create_change("../unsafe", str(tmp_path))

    assert result["ok"] is False
    assert "unsupported characters" in result["error"]
    run_mock.assert_not_called()


def test_openspec_create_change_returns_status_payload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Create change should run creation and then return structured status."""
    monkeypatch.setattr(openspec_tools, "check_write_access", Mock())
    run_mock = _patch_run_routed_command(
        monkeypatch,
        side_effect=[
            _routed_result(stdout="Created change"),
            _routed_result(stdout=json.dumps({"changeName": "new-change"})),
        ],
    )

    result = openspec_tools.openspec_create_change("new-change", str(tmp_path))

    assert result["ok"] is True
    assert result["status"] == {"changeName": "new-change"}
    assert run_mock.call_args_list[0].args[0] == [
        "openspec",
        "new",
        "change",
        "new-change",
    ]
    assert run_mock.call_args_list[1].args[0] == [
        "openspec",
        "status",
        "--change",
        "new-change",
        "--json",
    ]


def test_openspec_validate_item_rejects_invalid_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validation tool should reject unsupported validate types."""
    run_mock = _patch_run_routed_command(monkeypatch)

    result = openspec_tools.openspec_validate_item(
        project_path="/tmp",
        item_name="some-change",
        item_type="all",
    )

    assert result["ok"] is False
    assert "item_type" in result["error"]
    run_mock.assert_not_called()


def test_openspec_get_apply_instructions_uses_apply_artifact(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Apply instructions should call `openspec instructions apply --change ... --json`."""
    run_mock = _patch_run_routed_command(
        monkeypatch,
        return_value=_routed_result(stdout=json.dumps({"state": "ready"})),
    )

    result = openspec_tools.openspec_get_apply_instructions("new-change", str(tmp_path))

    assert result["ok"] is True
    assert result["data"] == {"state": "ready"}
    assert run_mock.call_args.args[0] == [
        "openspec",
        "instructions",
        "apply",
        "--change",
        "new-change",
        "--json",
    ]
