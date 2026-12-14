"""Tests for ephemeral TestMu / session workspace path helpers."""

from __future__ import annotations

import os
import tempfile

from src.utils import ephemeral_tooling_paths as etp
from src.utils.session_workspace import (
    bind_session_workspace,
    release_session_workspace,
)


class TestTestmuTempPaths:
    def test_accepts_testmu_temp_prefix(self) -> None:
        path = os.path.join(
            tempfile.gettempdir(), "testmu-your-app-abc123", "test.spec.ts"
        )
        assert etp.is_testmu_temp_path(path) is True  # nosec

    def test_accepts_literal_tmp_testmu_prefix(self) -> None:
        """Skill paths use ``/tmp/testmu-*`` even when gettempdir() is not ``/tmp``."""
        assert etp.is_testmu_temp_path("/tmp/testmu-your-app-layout") is True  # nosec

    def test_rejects_unrelated_temp_path(self) -> None:
        path = os.path.join(tempfile.gettempdir(), "other-project", "file.txt")
        assert etp.is_testmu_temp_path(path) is False  # nosec


class TestSessionWorkspacePaths:
    def test_session_workspace_path_detected(self) -> None:
        root = bind_session_workspace("test-session-ephemeral")
        try:
            nested = os.path.join(root, "package.json")
            assert etp.is_session_workspace_path(nested) is True  # nosec
            assert etp.is_ephemeral_tooling_path(nested) is True  # nosec
        finally:
            release_session_workspace()

    def test_outside_session_workspace_rejected(self) -> None:
        bind_session_workspace("test-session-ephemeral-2")
        try:
            assert etp.is_session_workspace_path("/tmp/not-the-workspace") is False  # nosec
        finally:
            release_session_workspace()


class TestEphemeralPathsOnly:
    def test_all_ephemeral_paths_required(self) -> None:
        tmp = os.path.join(tempfile.gettempdir(), "testmu-demo", "a.txt")
        assert etp.ephemeral_tooling_paths_only([tmp]) is True  # nosec
        assert (
            etp.ephemeral_tooling_paths_only(
                [tmp, os.path.join(tempfile.gettempdir(), "testmu-demo", "b.txt")]
            )
            is True
        )  # nosec
        assert etp.ephemeral_tooling_paths_only([tmp, "/etc/passwd"]) is False  # nosec


class TestTestmuPathMapping:
    def test_maps_temp_testmu_dir_into_session_workspace(self) -> None:
        root = bind_session_workspace("test-session-map")
        try:
            tmp_project = os.path.join(
                tempfile.gettempdir(), "testmu-your-app-layout", "package.json"
            )
            mapped = etp.map_testmu_path_to_session_workspace(tmp_project)
            assert mapped == os.path.join(
                root, "testmu-your-app-layout", "package.json"
            )  # nosec
            session, executor_path = etp.resolve_executor_hosted_path(tmp_project)
            assert session == "test-session-map"  # nosec
            assert executor_path == mapped  # nosec
        finally:
            release_session_workspace()

    def test_maps_literal_tmp_testmu_dir(self) -> None:
        root = bind_session_workspace("test-session-literal-tmp")
        try:
            mapped = etp.map_testmu_path_to_session_workspace(
                "/tmp/testmu-your-app-layout"
            )
            assert mapped == os.path.join(root, "testmu-your-app-layout")  # nosec
        finally:
            release_session_workspace()

    def test_non_testmu_temp_path_is_mapped(self) -> None:
        root = bind_session_workspace("test-session-map-2")
        try:
            mapped = etp.map_temp_path_to_session_workspace("/tmp/other-project")
            assert mapped == os.path.join(root, "other-project")  # nosec
            session, executor_path = etp.resolve_executor_hosted_path(
                "/tmp/other-project/package.json"
            )
            assert session == "test-session-map-2"  # nosec
            assert executor_path == os.path.join(root, "other-project", "package.json")  # nosec
        finally:
            release_session_workspace()


class TestRemapCommandPaths:
    def test_find_testmu_temp_path_is_remapped(self) -> None:
        root = bind_session_workspace("test-session-find")
        try:
            remapped = etp.remap_command_paths_for_executor(
                ["find", "/tmp/testmu-your-app-layout", "-type", "f"]
            )
            assert remapped == [
                "find",
                os.path.join(root, "testmu-your-app-layout"),
                "-type",
                "f",
            ]  # nosec
        finally:
            release_session_workspace()

    def test_exec_root_maps_to_session_workspace(self) -> None:
        root = bind_session_workspace("test-session-exec-root")
        try:
            assert etp.is_executor_exec_root("/workspace/exec") is True  # nosec
            _, mapped = etp.resolve_executor_hosted_path("/workspace/exec")
            assert mapped == root  # nosec
            remapped = etp.remap_command_paths_for_executor(
                [
                    "find",
                    "/workspace/exec",
                    "-name",
                    "package.json",
                    "-path",
                    "*testmu*",
                ]
            )
            assert remapped[1] == root  # nosec
        finally:
            release_session_workspace()

    def test_system_temp_root_maps_to_session_workspace(self) -> None:
        root = bind_session_workspace("test-session-tmp-root")
        try:
            assert etp.is_system_temp_root("/tmp") is True  # nosec
            _, mapped = etp.resolve_executor_hosted_path("/tmp")
            assert mapped == root  # nosec
            remapped = etp.remap_command_paths_for_executor(["ls", "/tmp"])
            assert remapped == ["ls", root]  # nosec
        finally:
            release_session_workspace()


class TestAdkMediaAndFilePrefixes:
    def test_unwrap_file_prefix_and_signed_query(self) -> None:
        assert etp.unwrap_agent_file_path("FILE:/tmp/page.pdf") == "/tmp/page.pdf"  # nosec
        assert (
            etp.unwrap_agent_file_path(  # nosec
                "/browser-media/browser/x.png?exp=1&sig=abc"
            )
            == "/browser-media/browser/x.png"
        )

    def test_browser_media_stays_local_when_session_bound(
        self, tmp_path, monkeypatch
    ) -> None:
        media = tmp_path / "browser-media"
        shot = media / "browser" / "x.png"
        shot.parent.mkdir(parents=True)
        shot.write_bytes(b"PNG")
        monkeypatch.setattr(etp.settings, "BROWSER_MEDIA_PATH", str(media))
        monkeypatch.setattr(
            "src.utils.session_workspace.settings.CODE_EXECUTOR_WORKSPACE_PATH",
            str(tmp_path / "exec"),
        )
        root = bind_session_workspace("media-session")
        try:
            session, resolved = etp.resolve_executor_hosted_path(
                "/browser-media/browser/x.png?exp=9&sig=abc"
            )
            assert session is None  # nosec
            assert resolved == str(shot.resolve())  # nosec
            session_disk, resolved_disk = etp.resolve_executor_hosted_path(str(shot))
            assert session_disk is None  # nosec
            assert resolved_disk == str(shot.resolve())  # nosec
            session_pdf, mapped_pdf = etp.resolve_executor_hosted_path(
                "FILE:/tmp/page.pdf"
            )
            assert session_pdf == "media-session"  # nosec
            assert mapped_pdf == os.path.join(root, "page.pdf")  # nosec
        finally:
            release_session_workspace()

    def test_rejects_browser_media_traversal(self, tmp_path, monkeypatch) -> None:
        media = tmp_path / "browser-media"
        media.mkdir()
        monkeypatch.setattr(etp.settings, "BROWSER_MEDIA_PATH", str(media))
        assert (  # nosec
            etp.resolve_adk_media_disk_path("/browser-media/../../etc/passwd") is None
        )
