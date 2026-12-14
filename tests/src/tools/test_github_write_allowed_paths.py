"""Focused tests for the shared write-agent GitHub tools."""

import os
from collections.abc import Generator
from unittest.mock import MagicMock, call, patch

import pytest  # type: ignore[import-not-found]

import src.tools.github_write_allowed_paths as target_module


@pytest.fixture(autouse=True)
def _disable_authz_strict_mode() -> Generator[None]:
    """Write-capable tools require an authorization context in strict mode.

    These are direct unit tests of the underlying git plumbing (no Slack
    orchestrator authorization context available), so relax strict mode --
    mirrors the documented dev/test escape hatch in ``src.tools.authz``.
    """
    with patch.object(target_module.settings, "AUTHZ_STRICT_MODE", False):
        yield


@pytest.fixture
def mock_logger() -> Generator[MagicMock]:
    with patch.object(target_module, "logger") as mock:
        yield mock


@pytest.fixture
def mock_run_command() -> Generator[MagicMock]:
    with patch.object(target_module, "run_command") as mock:
        mock.return_value = ""
        yield mock


class TestCloneRepository:
    @patch.object(target_module, "validate_github_organization", return_value=True)
    @patch("tempfile.mkdtemp")
    @patch("shutil.rmtree")
    def test_clone_repository_success(
        self,
        mock_rmtree: MagicMock,
        mock_mkdtemp: MagicMock,
        _mock_validate: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        mock_mkdtemp.return_value = "/tmp/mock_temp/new_repo"  # nosec

        def fake_run(cmd, working_directory=None, expect_failure=False):
            if cmd[:3] == ["git", "rev-parse", "--is-inside-work-tree"]:
                return "Command failed with exit code 128:\n"
            if cmd[:3] == ["git", "branch", "--show-current"]:
                return "master"
            return ""

        mock_run_command.side_effect = fake_run

        result = target_module.clone_repository("https://github.com/owner/repo.git")

        assert result == "/tmp/mock_temp/new_repo/repo\ndefault_branch: master"  # nosec
        mock_run_command.assert_any_call(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "https://github.com/owner/repo.git",
                "/tmp/mock_temp/new_repo/repo",
            ],
            working_directory="/tmp/mock_temp/new_repo",
        )
        mock_rmtree.assert_not_called()

    @patch.object(target_module, "validate_github_organization", return_value=True)
    @patch("tempfile.mkdtemp")
    def test_clone_fetches_default_branch_when_tracking_ref_missing(
        self,
        mock_mkdtemp: MagicMock,
        _mock_validate: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        """Single-branch feature clones omit origin/<default>; fetch it before set-head."""
        mock_mkdtemp.return_value = "/tmp/mock_temp/new_repo"  # nosec
        repo_path = "/tmp/mock_temp/new_repo/repo"

        def fake_run(cmd, working_directory=None, expect_failure=False):
            if cmd[:3] == ["git", "rev-parse", "--is-inside-work-tree"]:
                return "Command failed with exit code 128:\n"
            if cmd[:3] == ["git", "rev-parse", "--verify"]:
                return "Command failed with exit code 1:\n"
            return ""

        mock_run_command.side_effect = fake_run

        with patch.object(
            target_module, "detect_default_branch", return_value="master"
        ):
            result = target_module.clone_repository(
                "https://github.com/owner/repo.git", branch="openspec/fix-x"
            )

        assert result == f"{repo_path}\ndefault_branch: master"  # nosec
        mock_run_command.assert_any_call(
            ["git", "rev-parse", "--verify", "refs/remotes/origin/master"],
            working_directory=repo_path,
            expect_failure=True,
        )
        mock_run_command.assert_any_call(
            [
                "git",
                "fetch",
                "origin",
                "+refs/heads/master:refs/remotes/origin/master",
            ],
            working_directory=repo_path,
        )
        mock_run_command.assert_any_call(
            ["git", "remote", "set-head", "origin", "master"],
            working_directory=repo_path,
        )

    @patch.object(target_module, "validate_github_organization", return_value=True)
    @patch("tempfile.mkdtemp")
    def test_clone_repository_with_npm_install(
        self,
        mock_mkdtemp: MagicMock,
        _mock_validate: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        mock_mkdtemp.return_value = "/tmp/mock_temp/new_repo"  # nosec

        def fake_run(cmd, working_directory=None, expect_failure=False):
            if cmd[:3] == ["git", "rev-parse", "--is-inside-work-tree"]:
                return "Command failed with exit code 128:\n"
            if cmd[:3] == ["git", "branch", "--show-current"]:
                return "master"
            return ""

        mock_run_command.side_effect = fake_run

        result = target_module.clone_repository_with_npm_install(
            "git@github.com:owner/repo.git"
        )

        assert result == "/tmp/mock_temp/new_repo/repo\ndefault_branch: master"  # nosec
        mock_run_command.assert_any_call(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "https://github.com/owner/repo.git",
                "/tmp/mock_temp/new_repo/repo",
            ],
            working_directory="/tmp/mock_temp/new_repo",
        )
        mock_run_command.assert_any_call(
            ["npm", "install"],
            working_directory="/tmp/mock_temp/new_repo/repo",
        )

    @patch.object(target_module, "validate_github_organization", return_value=True)
    def test_clone_repository_reuses_session_dir(
        self, _mock_validate: MagicMock, mock_run_command: MagicMock, tmp_path
    ) -> None:
        from src.utils.session_workspace import (
            bind_session_workspace,
            release_session_workspace,
        )

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(
            target_module.settings, "CODE_EXECUTOR_WORKSPACE_PATH", str(tmp_path)
        )
        from src.utils import session_workspace as sw

        monkeypatch.setattr(sw.settings, "CODE_EXECUTOR_WORKSPACE_PATH", str(tmp_path))
        monkeypatch.setattr(
            sw.settings, "CODE_EXECUTOR_URL", "http://code-executor:8001"
        )

        bind_session_workspace("ci-clone")
        clone_dir = os.path.join(tmp_path, "exec", "ci-clone", "clones", "owner")
        repo_path = os.path.join(clone_dir, "repo")
        state = {"cloned": False}

        def fake_run(cmd, working_directory=None, expect_failure=False):
            if cmd[:2] == ["git", "clone"]:
                state["cloned"] = True
                return ""
            if cmd[:3] == ["git", "rev-parse", "--is-inside-work-tree"]:
                return (
                    "true"
                    if state["cloned"]
                    else "Command failed with exit code 128:\n"
                )
            if cmd[:3] == ["git", "branch", "--show-current"]:
                return "main"
            if cmd[:2] == ["git", "ls-files"]:
                return "README.md\n"
            return ""

        mock_run_command.side_effect = fake_run
        try:
            first = target_module.clone_repository("https://github.com/owner/repo.git")
            second = target_module.clone_repository("https://github.com/owner/repo.git")
        finally:
            release_session_workspace()
            monkeypatch.undo()

        assert first.startswith(repo_path)  # nosec
        assert second.startswith(repo_path)  # nosec
        clone_calls = [
            c
            for c in mock_run_command.call_args_list
            if c.args and c.args[0][:2] == ["git", "clone"]
        ]
        assert len(clone_calls) == 1  # nosec

    @patch.object(target_module, "validate_github_organization", return_value=True)
    @patch("tempfile.mkdtemp")
    def test_clone_repository_includes_file_listing(
        self,
        mock_mkdtemp: MagicMock,
        _mock_validate: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        mock_mkdtemp.return_value = "/tmp/mock_temp/new_repo"  # nosec

        def fake_run(
            cmd: list[str],
            working_directory: str | None = None,
            expect_failure: bool = False,
        ) -> str:
            if cmd[:3] == ["git", "rev-parse", "--is-inside-work-tree"]:
                return "Command failed with exit code 128:\n"
            if cmd[:3] == ["git", "branch", "--show-current"]:
                return "main"
            if cmd[:2] == ["git", "ls-files"]:
                return "src/app/page.tsx\nsrc/app/layout.tsx\npackage.json\n"
            return ""

        mock_run_command.side_effect = fake_run

        result = target_module.clone_repository("https://github.com/owner/repo.git")

        lines = result.splitlines()
        assert lines[0] == "/tmp/mock_temp/new_repo/repo"  # nosec
        assert lines[1] == "default_branch: main"  # nosec
        assert "files (3 total):" in result  # nosec
        assert "package.json" in result  # nosec
        mock_run_command.assert_any_call(
            ["git", "ls-files"],
            working_directory="/tmp/mock_temp/new_repo/repo",  # nosec
        )

    @patch.object(target_module, "validate_github_organization", return_value=True)
    @patch("tempfile.mkdtemp")
    def test_clone_repository_truncates_large_file_listing(
        self,
        mock_mkdtemp: MagicMock,
        _mock_validate: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        mock_mkdtemp.return_value = "/tmp/mock_temp/new_repo"  # nosec
        total = target_module._CLONE_LISTING_MAX_FILES + 25

        def fake_run(
            cmd: list[str],
            working_directory: str | None = None,
            expect_failure: bool = False,
        ) -> str:
            if cmd[:3] == ["git", "rev-parse", "--is-inside-work-tree"]:
                return "Command failed with exit code 128:\n"
            if cmd[:3] == ["git", "branch", "--show-current"]:
                return "main"
            if cmd[:2] == ["git", "ls-files"]:
                return "\n".join(f"file_{i:04d}.ts" for i in range(total))
            return ""

        mock_run_command.side_effect = fake_run

        result = target_module.clone_repository("https://github.com/owner/repo.git")

        assert f"files ({total} total):" in result  # nosec
        assert "and 25 more" in result  # nosec
        assert "file_0199.ts" in result  # nosec
        assert "file_0200.ts" not in result  # nosec

    @patch.object(target_module, "validate_github_organization", return_value=True)
    @patch("tempfile.mkdtemp")
    def test_clone_repository_listing_failure_keeps_plain_result(
        self,
        mock_mkdtemp: MagicMock,
        _mock_validate: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        mock_mkdtemp.return_value = "/tmp/mock_temp/new_repo"  # nosec

        def fake_run(
            cmd: list[str],
            working_directory: str | None = None,
            expect_failure: bool = False,
        ) -> str:
            if cmd[:3] == ["git", "rev-parse", "--is-inside-work-tree"]:
                return "Command failed with exit code 128:\n"
            if cmd[:3] == ["git", "branch", "--show-current"]:
                return "main"
            if cmd[:2] == ["git", "ls-files"]:
                return "Command failed with exit code 128:\n"
            return ""

        mock_run_command.side_effect = fake_run

        result = target_module.clone_repository("https://github.com/owner/repo.git")

        assert result == (  # nosec
            "/tmp/mock_temp/new_repo/repo\ndefault_branch: main"
        )


class TestSwitchBranch:
    def test_checks_out_existing_local_branch(
        self, mock_run_command: MagicMock
    ) -> None:
        mock_run_command.side_effect = ["* qa/existing\n", ""]

        result = target_module.switch_branch("/repo", "qa/existing")

        assert result == "Switched to branch 'qa/existing'."  # nosec
        assert mock_run_command.call_args_list == [
            call(
                ["git", "branch", "--list", "qa/existing"],
                working_directory="/repo",
            ),
            call(["git", "checkout", "qa/existing"], working_directory="/repo"),
        ]

    def test_fetches_exact_remote_ref_before_tracking_checkout(
        self, mock_run_command: MagicMock
    ) -> None:
        branch = "qa/new-branch"
        mock_run_command.side_effect = ["", "", "", "", ""]

        result = target_module.switch_branch("/repo", branch)

        assert result == (  # nosec
            "Switched to branch 'qa/new-branch' (tracked from origin/qa/new-branch)."
        )
        assert mock_run_command.call_args_list == [
            call(["git", "branch", "--list", branch], working_directory="/repo"),
            call(
                [
                    "git",
                    "fetch",
                    "origin",
                    "+refs/heads/qa/new-branch:refs/remotes/origin/qa/new-branch",
                ],
                working_directory="/repo",
            ),
            call(
                ["git", "config", "--get-all", "remote.origin.fetch"],
                working_directory="/repo",
            ),
            call(
                ["git", "remote", "set-branches", "--add", "origin", "*"],
                working_directory="/repo",
            ),
            call(
                ["git", "checkout", "--track", "origin/qa/new-branch"],
                working_directory="/repo",
            ),
        ]

    @pytest.mark.parametrize(
        "fetch_mapping",
        [
            "+refs/heads/qa/new-branch:refs/remotes/origin/qa/new-branch\n",
            "+refs/heads/qa/*:refs/remotes/origin/qa/*\n",
            "+refs/heads/*:refs/remotes/origin/*\n",
        ],
    )
    def test_existing_covering_mapping_is_not_duplicated(
        self,
        fetch_mapping: str,
        mock_run_command: MagicMock,
    ) -> None:
        mock_run_command.side_effect = [
            "",
            "",
            fetch_mapping,
            "",
        ]

        result = target_module.switch_branch("/repo", "qa/new-branch")

        assert "tracked from origin/qa/new-branch" in result  # nosec
        assert all(  # nosec
            call_args.args[0][:3] != ["git", "remote", "set-branches"]
            for call_args in mock_run_command.call_args_list
        )

    def test_missing_remote_branch_does_not_persist_fetch_mapping(
        self, mock_run_command: MagicMock
    ) -> None:
        mock_run_command.side_effect = [
            "",
            "Command failed: couldn't find remote ref",
        ]

        result = target_module.switch_branch("/repo", "qa/missing")

        assert result.startswith(  # nosec
            "Failed to switch to branch 'qa/missing': fetch failed"
        )
        assert mock_run_command.call_count == 2  # nosec


class TestCheckoutCommit:
    @patch.object(target_module.os.path, "isdir", return_value=True)
    @patch.object(target_module, "_switch_branch_with_runner", return_value="switched")
    def test_delegates_local_branch_to_switch_branch(
        self,
        mock_switch: MagicMock,
        _mock_isdir: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        mock_run_command.return_value = "* qa/existing\n"

        result = target_module.checkout_commit("/repo", "qa/existing")

        assert result == "switched"  # nosec
        mock_switch.assert_called_once_with(
            "/repo", "qa/existing", command_runner=mock_run_command
        )

    @patch.object(target_module.os.path, "isdir", return_value=True)
    @patch.object(target_module, "_switch_branch_with_runner", return_value="switched")
    def test_delegates_remote_branch_to_switch_branch(
        self,
        mock_switch: MagicMock,
        _mock_isdir: MagicMock,
        mock_run_command: MagicMock,
    ) -> None:
        mock_run_command.side_effect = ["", "<sha>\trefs/heads/qa/remote\n"]

        result = target_module.checkout_commit("/repo", "origin/qa/remote")

        assert result == "switched"  # nosec
        mock_switch.assert_called_once_with(
            "/repo", "qa/remote", command_runner=mock_run_command
        )
        mock_run_command.assert_has_calls(
            [
                call(
                    ["git", "branch", "--list", "qa/remote"],
                    working_directory="/repo",
                ),
                call(
                    [
                        "git",
                        "ls-remote",
                        "--heads",
                        "origin",
                        "refs/heads/qa/remote",
                    ],
                    working_directory="/repo",
                ),
            ]
        )

    @patch.object(target_module.os.path, "isdir", return_value=True)
    def test_preserves_commit_checkout_flow(
        self, _mock_isdir: MagicMock, mock_run_command: MagicMock
    ) -> None:
        mock_run_command.side_effect = ["", "", "false\n", ""]

        result = target_module.checkout_commit("/repo", "a1b2c3d")

        assert result == "Checked out 'a1b2c3d' in /repo."  # nosec
        mock_run_command.assert_has_calls(
            [
                call(
                    ["git", "branch", "--list", "a1b2c3d"],
                    working_directory="/repo",
                ),
                call(
                    [
                        "git",
                        "ls-remote",
                        "--heads",
                        "origin",
                        "refs/heads/a1b2c3d",
                    ],
                    working_directory="/repo",
                ),
                call(
                    ["git", "rev-parse", "--is-shallow-repository"],
                    working_directory="/repo",
                ),
                call(["git", "checkout", "a1b2c3d"], working_directory="/repo"),
            ]
        )


class TestCreateBranch:
    def test_create_branch_success(self, mock_run_command: MagicMock) -> None:
        result = target_module.create_branch("/repo", "new-feat", from_branch="master")

        assert "created locally" in result  # nosec
        mock_run_command.assert_has_calls(
            [
                call(["git", "fetch", "origin"], working_directory="/repo"),
                call(
                    ["git", "checkout", "-b", "new-feat", "origin/master"],
                    working_directory="/repo",
                ),
            ]
        )

    def test_create_branch_auto_detects_default_branch_when_omitted(
        self, mock_run_command: MagicMock
    ) -> None:
        mock_run_command.side_effect = [
            "",  # git fetch origin
            # detect_default_branch: symbolic-ref resolves to origin/main
            "origin/main\n",  # git symbolic-ref --short refs/remotes/origin/HEAD
            "",  # git checkout -b new-feat origin/main
        ]

        result = target_module.create_branch("/repo", "new-feat")

        assert "created locally" in result  # nosec
        assert (  # nosec
            call(
                ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                working_directory="/repo",
                expect_failure=True,
            )
            in mock_run_command.call_args_list
        )
        assert (  # nosec
            call(
                ["git", "checkout", "-b", "new-feat", "origin/main"],
                working_directory="/repo",
            )
            in mock_run_command.call_args_list
        )


class TestDetectDefaultBranch:
    def test_prefers_symbolic_ref(self, mock_run_command: MagicMock) -> None:
        mock_run_command.return_value = "origin/develop\n"

        assert target_module.detect_default_branch("/repo") == "develop"  # nosec
        mock_run_command.assert_called_once_with(
            ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
            working_directory="/repo",
            expect_failure=True,
        )

    def test_falls_back_to_remote_show(self, mock_run_command: MagicMock) -> None:
        mock_run_command.side_effect = [
            "Command failed with exit code 1:\n",  # symbolic-ref unavailable
            "* remote origin\n  HEAD branch: main\n",  # remote show origin
        ]

        assert target_module.detect_default_branch("/repo") == "main"  # nosec

    def test_falls_back_to_ls_remote(self, mock_run_command: MagicMock) -> None:
        mock_run_command.side_effect = [
            "Command failed with exit code 1:\n",  # symbolic-ref unavailable
            "Command failed with exit code 1:\n",  # remote show unavailable
            "ref: refs/heads/trunk\tHEAD\n<sha>\tHEAD\n",  # ls-remote --symref
        ]

        assert target_module.detect_default_branch("/repo") == "trunk"  # nosec

    def test_falls_back_to_local_head(self, mock_run_command: MagicMock) -> None:
        mock_run_command.side_effect = [
            "Command failed with exit code 1:\n",  # symbolic-ref unavailable
            "Command failed with exit code 1:\n",  # remote show unavailable
            "Command failed with exit code 1:\n",  # ls-remote unavailable
            "master\n",  # git branch --show-current
        ]

        assert target_module.detect_default_branch("/repo") == "master"  # nosec

    def test_final_fallback_is_main(self, mock_run_command: MagicMock) -> None:
        mock_run_command.return_value = "Command failed with exit code 1:\n"

        assert target_module.detect_default_branch("/repo") == "main"  # nosec


class TestPushFiles:
    def test_push_files_clean_worktree_with_commits_ahead_still_pushes(
        self, mock_run_command: MagicMock, mock_logger: MagicMock
    ) -> None:
        """A clean worktree can still legitimately push (e.g. a retry) when the
        branch already has commits ahead of the default branch."""
        mock_run_command.side_effect = [
            "b\n",  # git branch --show-current
            "",  # git add .
            "",  # git status --porcelain
            "origin/main\n",  # git symbolic-ref (detect_default_branch)
            "2\n",  # git rev-list main..HEAD --count
            "",  # git push
        ]

        result = target_module.push_files("/repo", "b", "msg")

        assert "Pushed changes" in result  # nosec
        mock_run_command.assert_has_calls(
            [
                call(["git", "branch", "--show-current"], working_directory="/repo"),
                call(["git", "add", "."], working_directory="/repo"),
                call(["git", "status", "--porcelain"], working_directory="/repo"),
                call(
                    ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                    working_directory="/repo",
                    expect_failure=True,
                ),
                call(
                    ["git", "rev-list", "main..HEAD", "--count"],
                    working_directory="/repo",
                ),
                call(
                    ["git", "push", "--set-upstream", "origin", "b"],
                    working_directory="/repo",
                ),
            ]
        )
        mock_logger.info.assert_any_call("git_status_clean_proceeding_to_push")

    def test_push_files_clean_worktree_and_no_commits_ahead_returns_nothing_to_push(
        self, mock_run_command: MagicMock, mock_logger: MagicMock
    ) -> None:
        """A clean worktree with zero commits ahead of the default branch must
        not report false success — this is exactly the scenario that produced
        GitHub's "no commits between master and branch" error."""
        mock_run_command.side_effect = [
            "b\n",  # git branch --show-current
            "",  # git add .
            "",  # git status --porcelain
            "origin/main\n",  # git symbolic-ref (detect_default_branch)
            "0\n",  # git rev-list main..HEAD --count
        ]

        result = target_module.push_files("/repo", "b", "msg")

        assert "Nothing to push" in result  # nosec
        assert "Pushed changes" not in result  # nosec
        push_calls = [
            c
            for c in mock_run_command.call_args_list
            if c.args[0][:2] == ["git", "push"]
        ]
        assert push_calls == []  # nosec
        mock_logger.warning.assert_any_call(
            "push_files_nothing_to_push", branch="b", default_branch="main"
        )

    def test_push_files_creates_requested_branch_before_push(
        self, mock_run_command: MagicMock
    ) -> None:
        mock_run_command.side_effect = [
            "master\n",  # git branch --show-current
            "Command failed with exit code 1:\n",  # branch does not exist
            "",  # git checkout -b b
            "",  # git add .
            "M file.txt\n",  # git status --porcelain
            "",  # git commit
            "",  # git push
        ]

        result = target_module.push_files("/repo", "b", "msg")

        assert "Pushed changes" in result  # nosec
        assert (  # nosec
            call(["git", "rev-parse", "--verify", "b"], working_directory="/repo")
            in mock_run_command.call_args_list
        )
        assert (  # nosec
            call(["git", "checkout", "-b", "b"], working_directory="/repo")
            in mock_run_command.call_args_list
        )
        assert (  # nosec
            call(
                ["git", "push", "--set-upstream", "origin", "b"],
                working_directory="/repo",
            )
            in mock_run_command.call_args_list
        )


class TestCreatePullRequest:
    def test_create_pull_request_resolves_when_base_omitted(self) -> None:
        repo_response = MagicMock()
        repo_response.json.return_value = {"default_branch": "qa"}
        repo_response.raise_for_status.return_value = None
        response = MagicMock()
        response.status_code = 201
        response.json.return_value = {
            "number": 14,
            "html_url": "https://github.com/your-org/repo/pull/14",
        }

        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(
                target_module.httpx, "get", return_value=repo_response
            ) as mock_get,
            patch.object(
                target_module.httpx, "post", return_value=response
            ) as mock_post,
        ):
            result = target_module.create_pull_request(
                "your-org/repo",
                "",
                "feature/readme",
                "Add README",
                "Body",
            )

        assert "Pull request created successfully #14" in result  # nosec
        mock_get.assert_called_once()
        _, kwargs = mock_post.call_args
        assert kwargs["json"]["base"] == "qa"  # nosec

    def test_create_pull_request_uses_github_app_rest_api(self) -> None:
        repo_response = MagicMock()
        repo_response.json.return_value = {"default_branch": "master"}
        repo_response.raise_for_status.return_value = None
        response = MagicMock()
        response.status_code = 201
        response.json.return_value = {
            "number": 12,
            "html_url": "https://github.com/your-org/repo/pull/12",
        }

        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ) as mock_token,
            patch.object(
                target_module.httpx, "get", return_value=repo_response
            ) as mock_get,
            patch.object(
                target_module.httpx, "post", return_value=response
            ) as mock_post,
            patch.object(target_module, "run_command") as mock_run_command,
            patch.object(
                target_module.settings,
                "GITHUB_API_BASE_URL",
                "https://github.example/api/v3/",
            ),
            patch.object(target_module.settings, "GITHUB_API_VERSION", "2023-01-01"),
        ):
            result = target_module.create_pull_request(
                "your-org/repo",
                "main",
                "feature/readme",
                "Add README",
                "Body",
            )

        assert "Pull request created successfully #12" in result  # nosec
        assert "https://github.com/your-org/repo/pull/12" in result  # nosec
        mock_token.assert_called_once_with("your-org")
        mock_run_command.assert_not_called()
        mock_get.assert_called_once()
        mock_post.assert_called_once()
        get_args, get_kwargs = mock_get.call_args
        assert get_args[0] == "https://github.example/api/v3/repos/your-org/repo"  # nosec
        assert get_kwargs["headers"]["X-GitHub-Api-Version"] == "2023-01-01"  # nosec
        post_args, kwargs = mock_post.call_args
        assert post_args[0] == (  # nosec
            "https://github.example/api/v3/repos/your-org/repo/pulls"
        )
        assert kwargs["headers"]["Authorization"] == "Bearer ghs_app_token"  # nosec
        assert kwargs["headers"]["X-GitHub-Api-Version"] == "2023-01-01"  # nosec
        assert kwargs["json"] == {  # nosec
            "title": "Add README",
            "head": "feature/readme",
            "base": "master",
            "body": "Body",
            "draft": False,
        }

    def test_create_pull_request_sends_draft_true(self) -> None:
        repo_response = MagicMock()
        repo_response.json.return_value = {"default_branch": "master"}
        repo_response.raise_for_status.return_value = None
        response = MagicMock()
        response.status_code = 201
        response.json.return_value = {
            "number": 12,
            "html_url": "https://github.com/your-org/repo/pull/12",
        }

        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(target_module.httpx, "get", return_value=repo_response),
            patch.object(
                target_module.httpx, "post", return_value=response
            ) as mock_post,
        ):
            target_module.create_pull_request(
                "your-org/repo",
                "main",
                "feature/spec",
                "Spec only",
                "Body",
                draft="true",
            )

        _, kwargs = mock_post.call_args
        assert kwargs["json"]["draft"] is True  # nosec

    def test_create_pull_request_keeps_explicit_non_main_base(self) -> None:
        response = MagicMock()
        response.status_code = 201
        response.json.return_value = {
            "number": 13,
            "html_url": "https://github.com/your-org/repo/pull/13",
        }

        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(target_module.httpx, "get") as mock_get,
            patch.object(
                target_module.httpx, "post", return_value=response
            ) as mock_post,
        ):
            result = target_module.create_pull_request(
                "your-org/repo",
                "release",
                "feature/readme",
                "Add README",
                "Body",
            )

        assert "Pull request created successfully #13" in result  # nosec
        mock_get.assert_not_called()
        _, kwargs = mock_post.call_args
        assert kwargs["json"]["base"] == "release"  # nosec

    def test_create_pull_request_reports_github_rest_error(self) -> None:
        repo_response = MagicMock()
        repo_response.json.return_value = {"default_branch": "main"}
        repo_response.raise_for_status.return_value = None
        response = MagicMock()
        response.status_code = 422
        response.json.return_value = {
            "message": "Validation Failed",
            "errors": [{"message": "No commits between main and feature/readme"}],
        }

        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(target_module.httpx, "get", return_value=repo_response),
            patch.object(target_module.httpx, "post", return_value=response),
        ):
            result = target_module.create_pull_request(
                "your-org/repo",
                "main",
                "feature/readme",
                "Add README",
                "",
            )

        assert "HTTP 422" in result  # nosec
        assert "No commits between main and feature/readme" in result  # nosec
        assert "distinct delivery branch" in result  # nosec

    def test_create_pull_request_rejects_base_equal_head_before_api_call(self) -> None:
        """New repos often have default_branch == feature branch; catch head==base early."""
        repo_response = MagicMock()
        repo_response.json.return_value = {
            "default_branch": "openspec/add-client-levels-service"
        }
        repo_response.raise_for_status.return_value = None

        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(
                target_module.httpx, "get", return_value=repo_response
            ) as mock_get,
            patch.object(target_module.httpx, "post") as mock_post,
        ):
            # Agent requested master; resolver rewrites to default_branch which
            # equals head — the exact stumble from session 1785389383.917349.
            result = target_module.create_pull_request(
                "your-org/service-client-levels",
                "master",
                "openspec/add-client-levels-service",
                "OpenSpec: Client Levels",
                "Body",
            )

        assert "base and head resolve to the same branch" in result  # nosec
        assert "openspec/add-client-levels-service" in result  # nosec
        assert "delivery branch" in result  # nosec
        assert "Do not retry with the same base and head" in result  # nosec
        mock_get.assert_called_once()
        mock_post.assert_not_called()

    def test_create_pull_request_rejects_explicit_identical_base_and_head(
        self,
    ) -> None:
        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(target_module.httpx, "get") as mock_get,
            patch.object(target_module.httpx, "post") as mock_post,
        ):
            result = target_module.create_pull_request(
                "your-org/repo",
                "feature/same",
                "feature/same",
                "Title",
                "Body",
            )

        assert "base and head resolve to the same branch" in result  # nosec
        mock_get.assert_not_called()  # explicit non-main/master base, no lookup
        mock_post.assert_not_called()

    def test_create_pull_request_reports_app_token_failure(self) -> None:
        with patch.object(
            target_module.github_app_auth,
            "installation_token",
            side_effect=target_module.github_app_auth.GitHubAppAuthError(
                "No installation"
            ),
        ):
            result = target_module.create_pull_request(
                "your-org/repo",
                "main",
                "feature/readme",
                "Add README",
                "",
            )

        assert "Failed to create pull request: No installation" in result  # nosec


class TestUpdatePullRequestDescription:
    def test_update_pull_request_description_uses_github_app_rest_api(self) -> None:
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "number": 12,
            "html_url": "https://github.com/your-org/repo/pull/12",
        }

        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ) as mock_token,
            patch.object(
                target_module.httpx, "patch", return_value=response
            ) as mock_patch,
            patch.object(
                target_module.settings,
                "GITHUB_API_BASE_URL",
                "https://github.example/api/v3/",
            ),
            patch.object(target_module.settings, "GITHUB_API_VERSION", "2023-01-01"),
        ):
            result = target_module.update_pull_request_description(
                "your-org/repo",
                12,
                "## Summary\n- Updated fix",
            )

        assert "Pull request description updated successfully #12" in result  # nosec
        assert "https://github.com/your-org/repo/pull/12" in result  # nosec
        mock_token.assert_called_once_with("your-org")
        mock_patch.assert_called_once()
        patch_args, kwargs = mock_patch.call_args
        assert patch_args[0] == (  # nosec
            "https://github.example/api/v3/repos/your-org/repo/pulls/12"
        )
        assert kwargs["headers"]["Authorization"] == "Bearer ghs_app_token"  # nosec
        assert kwargs["headers"]["X-GitHub-Api-Version"] == "2023-01-01"  # nosec
        assert kwargs["json"] == {"body": "## Summary\n- Updated fix"}  # nosec

    def test_update_pull_request_description_rejects_empty_body(self) -> None:
        result = target_module.update_pull_request_description(
            "your-org/repo",
            12,
            "   ",
        )
        assert "cannot be empty" in result  # nosec

    def test_update_pull_request_description_reports_github_rest_error(self) -> None:
        response = MagicMock()
        response.status_code = 404
        response.json.return_value = {"message": "Not Found"}

        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(target_module.httpx, "patch", return_value=response),
        ):
            result = target_module.update_pull_request_description(
                "your-org/repo",
                99,
                "## Summary\n- Missing PR",
            )

        assert "HTTP 404" in result  # nosec
        assert "Not Found" in result  # nosec

    def test_update_pull_request_description_reports_app_token_failure(self) -> None:
        with patch.object(
            target_module.github_app_auth,
            "installation_token",
            side_effect=target_module.github_app_auth.GitHubAppAuthError(
                "No installation"
            ),
        ):
            result = target_module.update_pull_request_description(
                "your-org/repo",
                12,
                "## Summary\n- Body",
            )

        assert "Failed to update pull request description: No installation" in result  # nosec


class TestClosePullRequest:
    def test_close_pull_request_uses_github_app_rest_api(self) -> None:
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "number": 12,
            "html_url": "https://github.com/your-org/repo/pull/12",
            "state": "closed",
        }

        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ) as mock_token,
            patch.object(
                target_module.httpx, "patch", return_value=response
            ) as mock_patch,
            patch.object(
                target_module.settings,
                "GITHUB_API_BASE_URL",
                "https://github.example/api/v3/",
            ),
            patch.object(target_module.settings, "GITHUB_API_VERSION", "2023-01-01"),
        ):
            result = target_module.close_pull_request("your-org/repo", 12)

        assert "Pull request closed successfully #12" in result  # nosec
        mock_token.assert_called_once_with("your-org")
        mock_patch.assert_called_once()
        args, kwargs = mock_patch.call_args
        assert args[0].endswith("/repos/your-org/repo/pulls/12")  # nosec
        assert kwargs["json"] == {"state": "closed"}  # nosec

    def test_close_pull_request_rejects_invalid_repository(self) -> None:
        result = target_module.close_pull_request("not-a-repo", 1)
        assert "Failed to close pull request" in result  # nosec
        assert "owner/repo" in result  # nosec

    def test_close_pull_request_reports_app_token_failure(self) -> None:
        with patch.object(
            target_module.github_app_auth,
            "installation_token",
            side_effect=target_module.github_app_auth.GitHubAppAuthError(
                "No installation"
            ),
        ):
            result = target_module.close_pull_request("your-org/repo", 12)

        assert "Failed to close pull request: No installation" in result  # nosec


class TestLinkPullRequestToIssue:
    def _issue_response(self) -> MagicMock:
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "number": 12,
            "node_id": "ISSUE_NODE_ID",
            "pull_request": None,
        }
        return response

    def _pr_response(self, body: str = "Does the thing.") -> MagicMock:
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "number": 42,
            "node_id": "PR_NODE_ID",
            "html_url": "https://github.com/your-org/repo/pull/42",
            "state": "closed",
            "merged_at": "2026-09-04T08:00:00Z",
            "base": {"ref": "qa"},
            "body": body,
        }
        return response

    def _patch_response(self) -> MagicMock:
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "number": 42,
            "html_url": "https://github.com/your-org/repo/pull/42",
        }
        return response

    def _link_response(self) -> MagicMock:
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {
            "data": {
                "addCloseIssueReferences": {
                    "issue": {
                        "number": 12,
                        "url": "https://github.com/your-org/repo/issues/12",
                    }
                }
            }
        }
        return response

    def test_links_merged_non_default_pr_and_appends_keyword(self) -> None:
        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ) as mock_token,
            patch.object(
                target_module.httpx,
                "get",
                side_effect=[self._issue_response(), self._pr_response()],
            ) as mock_get,
            patch.object(
                target_module.httpx, "post", return_value=self._link_response()
            ) as mock_post,
            patch.object(
                target_module.httpx, "patch", return_value=self._patch_response()
            ) as mock_patch,
            patch.object(
                target_module.settings,
                "GITHUB_API_BASE_URL",
                "https://github.example/api/v3/",
            ),
        ):
            result = target_module.link_pull_request_to_issue(
                "your-org/repo",
                42,
                12,
            )

        assert "linked to your-org/repo#12" in result  # nosec
        assert "Development sidebar" in result  # nosec
        assert 'via "Closes #12"' in result  # nosec
        mock_token.assert_called_once_with("your-org")
        assert mock_get.call_count == 2  # nosec
        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        assert args[0] == "https://github.example/api/v3/graphql"  # nosec
        assert "addCloseIssueReferences" in kwargs["json"]["query"]  # nosec
        assert kwargs["json"]["variables"] == {  # nosec
            "issueId": "ISSUE_NODE_ID",
            "pullRequestIds": ["PR_NODE_ID"],
        }
        mock_patch.assert_called_once()
        _, patch_kwargs = mock_patch.call_args
        assert (  # nosec
            patch_kwargs["json"]["body"] == "Does the thing.\n\nCloses #12\n"
        )
        get_urls = [call.args[0] for call in mock_get.call_args_list]
        assert get_urls[0].endswith("/repos/your-org/repo/issues/12")  # nosec
        assert get_urls[1].endswith("/repos/your-org/repo/pulls/42")  # nosec

    def test_skips_body_patch_when_keyword_already_present(self) -> None:
        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(
                target_module.httpx,
                "get",
                side_effect=[
                    self._issue_response(),
                    self._pr_response("Fixes #12 already."),
                ],
            ),
            patch.object(
                target_module.httpx, "post", return_value=self._link_response()
            ) as mock_post,
            patch.object(target_module.httpx, "patch") as mock_patch,
        ):
            result = target_module.link_pull_request_to_issue(
                "your-org/repo",
                42,
                12,
            )

        assert "linked to your-org/repo#12" in result  # nosec
        assert "already referenced" in result  # nosec
        mock_post.assert_called_once()
        mock_patch.assert_not_called()

    def test_reports_body_patch_failure_without_hiding_sidebar_link(self) -> None:
        failed_patch = MagicMock()
        failed_patch.status_code = 403
        failed_patch.json.return_value = {"message": "Resource not accessible"}
        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(
                target_module.httpx,
                "get",
                side_effect=[self._issue_response(), self._pr_response()],
            ),
            patch.object(
                target_module.httpx, "post", return_value=self._link_response()
            ),
            patch.object(target_module.httpx, "patch", return_value=failed_patch),
        ):
            result = target_module.link_pull_request_to_issue(
                "your-org/repo",
                42,
                12,
            )

        assert "Development sidebar" in result  # nosec
        assert "could not be added to the PR body" in result  # nosec
        assert "HTTP 403" in result  # nosec

    def test_reports_graphql_errors_instead_of_false_success(self) -> None:
        error_response = MagicMock()
        error_response.status_code = 200
        error_response.json.return_value = {
            "errors": [{"message": "Resource not accessible by integration"}]
        }
        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(
                target_module.httpx,
                "get",
                side_effect=[self._issue_response(), self._pr_response()],
            ),
            patch.object(target_module.httpx, "post", return_value=error_response),
            patch.object(target_module.httpx, "patch") as mock_patch,
        ):
            result = target_module.link_pull_request_to_issue(
                "your-org/repo",
                42,
                12,
            )

        assert "Failed to link" in result  # nosec
        assert "Resource not accessible by integration" in result  # nosec
        mock_patch.assert_not_called()

    def test_cross_repo_uses_node_ids_and_qualified_keyword(self) -> None:
        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(
                target_module.httpx,
                "get",
                side_effect=[self._issue_response(), self._pr_response("")],
            ),
            patch.object(
                target_module.httpx, "post", return_value=self._link_response()
            ) as mock_post,
            patch.object(
                target_module.httpx, "patch", return_value=self._patch_response()
            ) as mock_patch,
        ):
            result = target_module.link_pull_request_to_issue(
                "your-org/app",
                42,
                12,
                issue_repository="your-org/other",
            )

        assert "linked to your-org/other#12" in result  # nosec
        _, kwargs = mock_post.call_args
        assert kwargs["json"]["variables"]["pullRequestIds"] == ["PR_NODE_ID"]  # nosec
        _, patch_kwargs = mock_patch.call_args
        assert (  # nosec
            patch_kwargs["json"]["body"] == "Closes your-org/other#12\n"
        )

    def test_rejects_linking_pr_to_itself(self) -> None:
        result = target_module.link_pull_request_to_issue("your-org/repo", 12, 12)
        assert "same GitHub item" in result  # nosec

    def test_rejects_when_target_is_a_pull_request(self) -> None:
        issue_response = MagicMock()
        issue_response.status_code = 200
        issue_response.json.return_value = {
            "number": 12,
            "pull_request": {
                "url": "https://api.github.com/repos/your-org/repo/pulls/12"
            },
        }
        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(target_module.httpx, "get", return_value=issue_response),
            patch.object(target_module.httpx, "patch") as mock_patch,
        ):
            result = target_module.link_pull_request_to_issue(
                "your-org/repo",
                42,
                12,
            )

        assert "is a pull request, not an issue" in result  # nosec
        mock_patch.assert_not_called()

    def test_reports_missing_issue(self) -> None:
        issue_response = MagicMock()
        issue_response.status_code = 404
        issue_response.json.return_value = {"message": "Not Found"}
        with (
            patch.object(
                target_module.github_app_auth,
                "installation_token",
                return_value="ghs_app_token",
            ),
            patch.object(target_module.httpx, "get", return_value=issue_response),
            patch.object(target_module.httpx, "patch") as mock_patch,
        ):
            result = target_module.link_pull_request_to_issue(
                "your-org/repo",
                42,
                12,
            )

        assert "HTTP 404" in result  # nosec
        mock_patch.assert_not_called()


class TestApplyPatch:
    @patch("os.path.exists", return_value=True)
    def test_apply_patch_conflict(
        self, _mock_exists: MagicMock, mock_run_command: MagicMock
    ) -> None:
        mock_run_command.return_value = "Command failed... patch does not apply"

        result = target_module.apply_patch("/repo", "conflict.patch")

        assert "Patch does not apply cleanly" in result  # nosec
