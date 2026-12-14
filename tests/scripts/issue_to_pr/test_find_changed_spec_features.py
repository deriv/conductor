"""Tests for OpenSpec feature-folder extraction from PR file lists."""

from __future__ import annotations

import io
import json
import sys

from scripts.issue_to_pr.changed_spec_paths import find_changed_spec_features, main


def test_ignores_spec_kit_paths() -> None:
    files = [{"filename": "specs/my-feature/spec.md", "status": "added"}]
    assert find_changed_spec_features(files) == []


def test_ignores_removed_files() -> None:
    files = [
        {
            "filename": "openspec/changes/old-feature/proposal.md",
            "status": "removed",
        }
    ]
    assert find_changed_spec_features(files) == []


def test_ignores_paths_outside_openspec_tree() -> None:
    files = [
        {"filename": "docs/specs/foo/spec.md", "status": "added"},
        {"filename": "specs/alpha/tasks.md", "status": "modified"},
    ]
    assert find_changed_spec_features(files) == []


def test_extracts_openspec_capability_folders() -> None:
    change = "openspec/changes/add-dark-mode-toggle-settings"
    files = [
        {
            "filename": f"{change}/specs/dark-mode-toggle/spec.md",
            "status": "added",
        },
        {
            "filename": f"{change}/specs/settings-page/spec.md",
            "status": "added",
        },
        {"filename": f"{change}/specs/design.md", "status": "added"},
        {"filename": f"{change}/specs/proposal.md", "status": "added"},
        {"filename": f"{change}/specs/tasks.md", "status": "added"},
    ]
    assert find_changed_spec_features(files) == [change]


def test_keeps_multiple_openspec_capabilities_without_change_root() -> None:
    change = "openspec/changes/add-dark-mode-toggle-settings"
    files = [
        {
            "filename": f"{change}/specs/dark-mode-toggle/spec.md",
            "status": "modified",
        },
        {
            "filename": f"{change}/specs/settings-page/spec.md",
            "status": "modified",
        },
    ]
    assert find_changed_spec_features(files) == [
        f"{change}/specs/dark-mode-toggle",
        f"{change}/specs/settings-page",
    ]


def test_collapses_openspec_capability_when_change_root_also_changed() -> None:
    change = "openspec/changes/cli-validate-issue-to-pr-setup"
    files = [
        {"filename": f"{change}/proposal.md", "status": "added"},
        {"filename": f"{change}/design.md", "status": "added"},
        {"filename": f"{change}/tasks.md", "status": "added"},
        {
            "filename": f"{change}/specs/conductor/spec.md",
            "status": "added",
        },
    ]
    assert find_changed_spec_features(files) == [change]


def test_extracts_openspec_change_when_only_change_artifacts_changed() -> None:
    change = "openspec/changes/add-dark-mode-toggle-settings"
    files = [
        {"filename": f"{change}/proposal.md", "status": "added"},
        {"filename": f"{change}/design.md", "status": "added"},
        {"filename": f"{change}/tasks.md", "status": "added"},
    ]
    assert find_changed_spec_features(files) == [change]


def test_extracts_archived_openspec_capability_folders() -> None:
    change = "openspec/changes/archive/2026-06-30-dark-mode"
    files = [
        {
            "filename": f"{change}/specs/dark-mode-toggle/spec.md",
            "status": "modified",
        }
    ]
    assert find_changed_spec_features(files) == [f"{change}/specs/dark-mode-toggle"]


def test_exclude_archive_skips_implementation_pr_archive() -> None:
    """Implementation PRs archive the change they just applied plus product files.

    Dispatch must not treat that as a new spec merge.
    """
    archived = "openspec/changes/archive/2026-08-25-fix-settings-translation-coverage"
    files = [
        {"filename": f"{archived}/proposal.md", "status": "added"},
        {"filename": f"{archived}/design.md", "status": "added"},
        {"filename": f"{archived}/tasks.md", "status": "added"},
        {
            "filename": f"{archived}/specs/app-i18n-localization/spec.md",
            "status": "added",
        },
        {
            "filename": "openspec/specs/app-i18n-localization/spec.md",
            "status": "modified",
        },
        {"filename": "src/messages/ar.json", "status": "modified"},
    ]
    assert find_changed_spec_features(files, include_archive=False) == []
    assert find_changed_spec_features(files) == [archived]


def test_exclude_archive_keeps_active_change_paths() -> None:
    change = "openspec/changes/add-dark-mode-toggle-settings"
    files = [
        {"filename": f"{change}/proposal.md", "status": "added"},
        {"filename": f"{change}/specs/dark-mode-toggle/spec.md", "status": "added"},
    ]
    assert find_changed_spec_features(files, include_archive=False) == [change]


def test_main_exclude_archive_flag(monkeypatch, capsys) -> None:
    archived = "openspec/changes/archive/2026-08-25-fix-i18n/proposal.md"
    monkeypatch.setattr(sys, "argv", ["changed_spec_paths.py", "--exclude-archive"])
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps([{"filename": archived, "status": "added"}])),
    )
    assert main() == 0
    assert capsys.readouterr().out == "[]\n"


def test_main_require_empty_fails_on_active_spec(monkeypatch, capsys) -> None:
    change = "openspec/changes/add-dark-mode-toggle-settings/proposal.md"
    monkeypatch.setattr(
        sys,
        "argv",
        ["changed_spec_paths.py", "--exclude-archive", "--require-empty"],
    )
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps([{"filename": change, "status": "added"}])),
    )
    assert main() == 1
    err = capsys.readouterr().err
    assert "Active OpenSpec changes remain" in err
    assert "openspec/changes/add-dark-mode-toggle-settings" in err


def test_main_require_empty_passes_when_only_archive_changed(
    monkeypatch, capsys
) -> None:
    archived = "openspec/changes/archive/2026-08-25-fix-i18n/proposal.md"
    monkeypatch.setattr(
        sys,
        "argv",
        ["changed_spec_paths.py", "--exclude-archive", "--require-empty"],
    )
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps([{"filename": archived, "status": "added"}])),
    )
    assert main() == 0
    assert capsys.readouterr().out == ""
