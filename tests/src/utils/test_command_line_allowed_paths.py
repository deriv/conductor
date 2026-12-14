"""Regression tests for shared allowed-path command validation."""

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.utils import command_line_allowed_paths as cl


def test_git_clone_with_depth_uses_repo_url_for_validation() -> None:
    """Shallow clone validation should skip flag values and validate the repo URL."""
    command = [
        "git",
        "clone",
        "--depth",
        "1",
        "git@github.com:your-org/business-rules.git",
    ]

    with (
        patch.object(cl, "validate_github_organization", return_value=True),
        patch.object(cl, "_validate_url", return_value=True) as mock_validate_url,
    ):
        assert cl.is_command_safe(command) is True  # nosec

    # The repo URL is validated (now by both the shared remote-URL guard and
    # the clone-specific check); nothing else in the command is.
    validated = {call.args[0] for call in mock_validate_url.call_args_list}
    assert validated == {"git@github.com:your-org/business-rules.git"}


def test_git_read_only_plumbing_commands_are_allowed() -> None:
    """`ls-tree`, `cat-file`, and `merge-base` are read-only repo introspection."""
    assert cl.is_command_safe(["git", "ls-tree", "-r", "HEAD", "--name-only"]) is True  # nosec
    assert cl.is_command_safe(["git", "cat-file", "-p", "abc123"]) is True  # nosec
    assert cl.is_command_safe(["git", "merge-base", "HEAD", "origin/main"]) is True  # nosec


def test_uv_sync_is_allowed() -> None:
    """Plain `uv sync` should pass validation."""
    assert cl.is_command_safe(["uv", "sync"]) is True  # nosec


def test_uv_unknown_subcommand_is_blocked() -> None:
    """Subcommands outside the allowlist (e.g. `uv venv`) must be rejected."""
    assert cl.is_command_safe(["uv", "venv"]) is False  # nosec


def test_uv_run_cannot_smuggle_a_blocked_command() -> None:
    """`uv run rm -rf /` must be blocked exactly like a bare `rm -rf /` would be."""
    assert cl.is_command_safe(["uv", "run", "rm", "-rf", "/"]) is False  # nosec
    assert cl.is_command_safe(["rm", "-rf", "/"]) is False  # nosec


def test_uv_run_allows_a_safe_wrapped_command() -> None:
    """`uv run` should permit a wrapped command that independently passes validation."""
    assert cl.is_command_safe(["uv", "run", "git", "status"]) is True  # nosec


def test_uvx_allows_only_the_vetted_tool_names() -> None:
    """`uvx` may only launch the two vetted tools, not arbitrary PyPI packages."""
    assert cl.is_command_safe(["uvx", "ruff", "check", "."]) is True  # nosec
    assert cl.is_command_safe(["uvx", "pytest", "-q"]) is True  # nosec
    assert cl.is_command_safe(["uvx", "some-random-package"]) is False  # nosec


def test_testmu_playwright_commands_are_allowed() -> None:
    """TestMu / Playwright invocations used by discovery_agent."""
    with patch.object(cl, "validate_path", return_value=True):
        assert cl.is_command_safe(["npx", "playwright", "test"]) is True  # nosec
        assert cl.is_command_safe(["npx", "hyperexecute", "playwright", "test"]) is True  # nosec
        assert cl.is_command_safe(["playwright", "install-deps"]) is True  # nosec
        assert (
            cl.is_command_safe(["npx", "playwright-node-sdk", "playwright", "test"])
            is True
        )  # nosec
        assert cl.is_command_safe(["playwright-node-sdk", "playwright", "test"]) is True  # nosec
        assert cl.is_command_safe(["npx", "malicious-tool", "run"]) is False  # nosec
        assert (
            cl.is_command_safe(["npx", "--yes", "lighthouse", "https://example.com"])
            is True
        )  # nosec
        assert (
            cl.is_command_safe(
                ["lighthouse", "https://example.com", "--output", "json"]
            )
            is True
        )  # nosec
        assert (
            cl.is_command_safe(
                ["lhci", "autorun", "--collect.url", "https://example.com"]
            )
            is True
        )  # nosec


def test_buildwright_commands_are_allowed() -> None:
    """BuildWright CLI + related make/npm paths used by issue-to-PR Go services."""
    with patch.object(cl, "validate_path", return_value=True):
        assert cl.is_command_safe(["npx", "buildwright", "init"]) is True  # nosec
        assert cl.is_command_safe(["npx", "--yes", "buildwright", "sync"]) is True  # nosec
        assert cl.is_command_safe(["buildwright", "init"]) is True  # nosec
        assert cl.is_command_safe(["buildwright", "sync"]) is True  # nosec
        assert cl.is_command_safe(["buildwright", "update"]) is True  # nosec
        assert cl.is_command_safe(["buildwright", "ship"]) is False  # nosec
        assert cl.is_command_safe(["make", "test"]) is True  # nosec
        assert cl.is_command_safe(["make", "sync"]) is True  # nosec
        assert (
            cl.is_command_safe(["make", "update-steering", "SKELETON_VERSION=v1.1.0"])
            is True
        )  # nosec
        assert cl.is_command_safe(["npm", "install", "-g", "buildwright"]) is True  # nosec
        assert (
            cl.is_command_safe(["bash", ".buildwright/scripts/sync-agents.sh"]) is False
        )  # nosec


def test_npx_tsc_no_emit_is_allowed() -> None:
    """Agents may typecheck with ``npx tsc --noEmit`` after writing specs."""
    with patch.object(cl, "validate_path", return_value=True):
        assert (
            cl.is_command_safe(["npx", "tsc", "--noEmit", "--project", "tsconfig.json"])
            is True
        )  # nosec
        assert cl.is_command_safe(["tsc", "--noEmit", "-p", "tsconfig.json"]) is True  # nosec


def test_atlas_migrate_hash_is_allowed() -> None:
    """db-schema agents must be able to refresh atlas.sum via run_command."""
    with patch.object(cl, "validate_path", return_value=True):
        assert cl.is_command_safe(["atlas", "migrate", "hash"]) is True  # nosec
        assert cl.is_command_safe(["atlas", "version"]) is True  # nosec
        assert cl.is_command_safe(["atlas", "schema", "inspect"]) is True  # nosec
        assert cl.is_command_safe(["atlas", "cloud", "login"]) is False  # nosec


def test_openspec_commands_are_allowed() -> None:
    """spec_agent OpenSpec lifecycle tools + skills must pass the allowlist."""
    with patch.object(cl, "validate_path", return_value=True):
        assert cl.is_command_safe(["openspec", "init", ".", "--tools", "pi"]) is True  # nosec
        assert (
            cl.is_command_safe(["openspec", "new", "change", "add-ecs-support"]) is True
        )  # nosec
        assert (
            cl.is_command_safe(
                ["openspec", "status", "--change", "add-ecs-support", "--json"]
            )
            is True
        )  # nosec
        assert (
            cl.is_command_safe(
                ["openspec", "instructions", "apply", "--change", "x", "--json"]
            )
            is True
        )  # nosec
        assert cl.is_command_safe(["openspec", "list", "--changes", "--json"]) is True  # nosec
        assert cl.is_command_safe(["openspec", "validate", "--json"]) is True  # nosec
        assert (
            cl.is_command_safe(["openspec", "archive", "add-ecs-support", "-y"]) is True
        )  # nosec
        assert cl.is_command_safe(["openspec", "show", "add-ecs-support"]) is True  # nosec
        assert cl.is_command_safe(["npx", "openspec", "status", "--json"]) is True  # nosec
        assert (
            cl.is_command_safe(["npx", "@fission-ai/openspec", "list", "--json"])
            is True
        )  # nosec
        assert cl.is_command_safe(["openspec", "explode"]) is False  # nosec


def test_common_node_test_runners_are_allowed() -> None:
    """npx / hyperexecute may wrap common JS test runners (not one SDK string)."""
    with patch.object(cl, "validate_path", return_value=True):
        assert (
            cl.is_command_safe(["npx", "mocha", "tests/x.js", "--timeout", "300000"])
            is True
        )  # nosec
        assert cl.is_command_safe(["npx", "jest", "tests/x.test.js"]) is True  # nosec
        assert cl.is_command_safe(["npx", "vitest", "run", "--coverage"]) is True  # nosec
        assert cl.is_command_safe(["npx", "wdio", "run", "wdio.conf.js"]) is True  # nosec
        assert (
            cl.is_command_safe(
                ["hyperexecute", "mocha", "tests/x.js", "--timeout", "300000"]
            )
            is True
        )  # nosec
        assert cl.is_command_safe(["npx", "evil-runner", "tests/x.js"]) is False  # nosec


def test_vitest_and_playwright_binaries_are_allowed() -> None:
    """Website builder verifier runs Vitest/Playwright via run_command (bare or npx)."""
    cwd = "/tmp/website-builder-home"
    with patch.object(cl, "validate_path", return_value=True):
        assert cl.is_command_safe(["vitest", "run", "--coverage"]) is True  # nosec
        assert (
            cl.is_command_safe(
                ["vitest", "run", "src/components/Button.test.tsx"],
                working_directory=cwd,
            )
            is True
        )  # nosec
        assert (
            cl.is_command_safe(
                [f"{cwd}/node_modules/.bin/vitest", "run", "--coverage"],
                working_directory=cwd,
            )
            is True
        )  # nosec
        assert cl.is_command_safe(["playwright", "test", "e2e/home.spec.ts"]) is True  # nosec
        assert (
            cl.is_command_safe(
                ["npx", "playwright", "test", "--project=chromium", "--reporter=list"]
            )
            is True
        )  # nosec
        assert (
            cl.is_command_safe(["npx", "@playwright/test", "test", "e2e/home.spec.ts"])
            is True
        )  # nosec
        assert cl.is_command_safe(["npm", "run", "test", "--", "--coverage"]) is True  # nosec


def test_pip_install_is_allowed() -> None:
    """pip/pip3 install for ephemeral Python toolchains (category, not package names)."""
    with patch.object(cl, "validate_path", return_value=True):
        assert cl.is_command_safe(["pip", "install", "selenium", "pytest"]) is True  # nosec
        assert (
            cl.is_command_safe(
                [
                    "pip3",
                    "install",
                    "selenium",
                    "--quiet",
                    "--break-system-packages",
                ]
            )
            is True
        )  # nosec
        assert (
            cl.is_command_safe(["python3", "-m", "pip", "install", "selenium"]) is True
        )  # nosec
        assert cl.is_command_safe(["python3", "-m", "http.server"]) is False  # nosec
        assert cl.is_command_safe(["pip", "download", "selenium"]) is False  # nosec


def test_node_modules_bin_via_node_is_allowed_with_cwd() -> None:
    """``node node_modules/.bin/<cli>`` is allowed when cwd is an ephemeral project."""
    cwd = "/tmp/testmu-layout-demo"
    with patch.object(cl, "validate_path", return_value=True):
        assert (
            cl.is_command_safe(
                [
                    "node",
                    "node_modules/.bin/hyperexecute",
                    "mocha",
                    "tests/x.js",
                ],
                working_directory=cwd,
            )
            is True
        )  # nosec
        assert (
            cl.is_command_safe(
                [
                    "node",
                    f"{cwd}/node_modules/.bin/hyperexecute",
                    "mocha",
                    "tests/x.js",
                ],
                working_directory=cwd,
            )
            is True
        )  # nosec


def test_ls_relative_node_modules_bin_with_cwd() -> None:
    """Relative ``ls node_modules/.bin`` uses working_directory for path checks."""
    cwd = "/tmp/testmu-layout-demo"
    with patch.object(cl, "validate_path", return_value=True) as mock_vp:
        assert (
            cl.is_command_safe(["ls", "node_modules/.bin/"], working_directory=cwd)
            is True
        )  # nosec
        mock_vp.assert_any_call(f"{cwd}/node_modules/.bin/")


def test_node_eval_remains_blocked() -> None:
    """Inline ``node -e`` must stay blocked (no arbitrary eval)."""
    assert cl.is_command_safe(["node", "-e", "console.log(1)"]) is False  # nosec


def test_npm_short_aliases_are_allowed() -> None:
    """Common npm shorthand (``i``, ``-D``) used when scaffolding TestMu projects."""
    with patch.object(cl, "validate_path", return_value=True):
        assert cl.is_command_safe(["npm", "i", "-D", "hyperexecute@latest"]) is True  # nosec
        assert (
            cl.is_command_safe(
                ["npm", "install", "--save-exact", "@playwright/test@1.61.0"]
            )
            is True
        )  # nosec


def test_npm_init_and_pkg_set_are_allowed() -> None:
    """Scaffolding may use ``npm init`` / ``npm pkg set`` in the temp project."""
    with patch.object(cl, "validate_path", return_value=True):
        assert cl.is_command_safe(["npm", "init", "-y"]) is True  # nosec
        assert (
            cl.is_command_safe(["npm", "pkg", "set", "scripts.test=playwright test"])
            is True
        )  # nosec
        assert cl.is_command_safe(["npm", "install"]) is True  # nosec


def test_npx_package_json_script_helpers_are_allowed() -> None:
    """``npx add-script`` / ``npx npe`` / ``npm exec npe`` for package.json scripts."""
    with patch.object(cl, "validate_path", return_value=True):
        assert (
            cl.is_command_safe(
                [
                    "npx",
                    "add-script",
                    "test:testmu",
                    "npx hyperexecute playwright test",
                ]
            )
            is True
        )  # nosec
        assert (
            cl.is_command_safe(
                [
                    "npx",
                    "npe",
                    "scripts.test:testmu",
                    "npx hyperexecute playwright test",
                ]
            )
            is True
        )  # nosec
        assert (
            cl.is_command_safe(
                [
                    "npm",
                    "exec",
                    "npe",
                    "--",
                    "scripts.test:testmu",
                    "npx hyperexecute playwright test",
                ]
            )
            is True
        )  # nosec


def test_unwrap_bash_cd_npm_install() -> None:
    """``bash -c 'cd DIR && npm install ...'`` rewrites to a direct npm argv list."""
    bash_cmd = [
        "bash",
        "-c",
        "cd /tmp/testmu-your-app-layout && npm install --save-dev "
        "hyperexecute@latest @playwright/test 2>&1 | tail -5",
    ]
    inner, cd_target = cl.unwrap_bash_cd_command(bash_cmd)
    assert cd_target == "/tmp/testmu-your-app-layout"  # nosec
    assert inner == [
        "npm",
        "install",
        "--save-dev",
        "hyperexecute@latest",
        "@playwright/test",
    ]  # nosec
    with patch.object(cl, "validate_path", return_value=True):
        assert cl.is_command_safe(inner) is True  # nosec


def test_prefer_local_playwright_node_sdk() -> None:
    local = "node_modules/.bin/playwright-node-sdk"
    assert cl.prefer_local_playwright_node_sdk(
        ["npx", "playwright-node-sdk", "playwright", "test"]
    ) == [local, "playwright", "test"]
    assert cl.prefer_local_playwright_node_sdk(
        ["npx", "--yes", "@lambdatest/playwright-node-sdk", "playwright", "test"]
    ) == [local, "playwright", "test"]
    assert cl.prefer_local_playwright_node_sdk(
        ["playwright-node-sdk", "playwright", "test"]
    ) == [local, "playwright", "test"]
    already = [local, "playwright", "test"]
    assert cl.prefer_local_playwright_node_sdk(already) == already
    npm = ["npm", "install"]
    assert cl.prefer_local_playwright_node_sdk(npm) is npm


def test_playwright_sdk_mismatch_error() -> None:
    msg = cl.playwright_sdk_mismatch_error(
        "",
        "Error: Cannot find module 'playwright'\nRequire stack:\n- helper.js",
    )
    assert msg is not None  # nosec
    assert "@playwright/test@1.61.0" in msg  # nosec
    assert "node_modules/.bin/playwright-node-sdk" in msg  # nosec
    assert "helper.js" in msg  # nosec
    assert cl.playwright_sdk_mismatch_error("ok", "") is None  # nosec


def test_git_not_a_repository_error() -> None:
    stderr = (
        "fatal: not a git repository (or any parent up to mount point /workspace)\n"
        "Stopping at filesystem boundary (GIT_DISCOVERY_ACROSS_FILESYSTEM not set)."
    )
    msg = cl.git_not_a_repository_error(["git", "status", "--short"], stderr)
    assert msg is not None  # nosec
    assert "clone_repository" in msg  # nosec
    assert "working_directory" in msg  # nosec
    # Non-git commands and unrelated git failures are left alone.
    assert cl.git_not_a_repository_error(["ls", "x"], stderr) is None  # nosec
    assert (  # nosec
        cl.git_not_a_repository_error(["git", "status"], "fatal: bad revision") is None
    )
    assert cl.git_not_a_repository_error([], stderr) is None  # nosec


def test_unwrap_bash_rejects_unsafe_shell() -> None:
    """General shell metacharacters must not unwrap into a bypass."""
    bash_cmd = ["bash", "-c", "cd /tmp && rm -rf /"]
    inner, cd_target = cl.unwrap_bash_cd_command(bash_cmd)
    assert cd_target is None  # nosec
    assert inner == bash_cmd  # nosec


def test_find_testmu_project_under_exec_root() -> None:
    """``find /workspace/exec … -path *testmu*`` is allowed when session-bound."""
    from src.utils.session_workspace import (
        bind_session_workspace,
        release_session_workspace,
    )

    cmd = [
        "find",
        "/workspace/exec",
        "-name",
        "package.json",
        "-path",
        "*testmu*",
        "-not",
        "-path",
        "*/node_modules/*",
    ]
    bind_session_workspace("sess-find")
    try:
        assert cl.is_command_safe(cmd) is True  # nosec
    finally:
        release_session_workspace()


def test_find_filesystem_root_rejected() -> None:
    assert (
        cl.is_command_safe(
            ["find", "/", "-iname", "*design-system-components*", "-maxdepth", "6"]
        )
        is False
    )
    assert cl.is_command_safe(["grep", "-rn", "country-menu", "/"]) is False


def test_parse_bash_cat_heredoc_write_testmu_package_json() -> None:
    """``bash -c 'cat > /tmp/testmu-* << …'`` parses for executor file write."""
    from src.utils.session_workspace import (
        bind_session_workspace,
        release_session_workspace,
    )

    script = (
        "cat > /tmp/testmu-your-app-layout/package.json << 'PKGJSON' "
        '{ "name": "your-app-layout-tests", "version": "1.0.0" } PKGJSON'
    )
    bind_session_workspace("sess-cat")
    try:
        parsed = cl.parse_bash_cat_heredoc_write(["bash", "-c", script])
        assert parsed is not None  # nosec
        path, content = parsed
        assert path == "/tmp/testmu-your-app-layout/package.json"  # nosec
        assert "your-app-layout-tests" in content  # nosec
    finally:
        release_session_workspace()


def test_ls_tmp_is_allowed_when_session_bound() -> None:
    """``ls /tmp`` must pass validation when a session workspace is bound."""
    from src.utils.session_workspace import (
        bind_session_workspace,
        release_session_workspace,
    )

    bind_session_workspace("sess-ls-tmp")
    try:
        assert cl.is_command_safe(["ls", "/tmp"]) is True  # nosec
    finally:
        release_session_workspace()


def test_openspec_doctor_context_workset_are_allowed() -> None:
    """doctor/context/workset must pass the openspec allowlist; store is not allowed."""
    with patch.object(cl, "validate_path", return_value=True):
        assert cl.is_command_safe(["openspec", "store", "list"]) is False  # nosec
        assert cl.is_command_safe(["openspec", "doctor"]) is True  # nosec
        assert cl.is_command_safe(["openspec", "context"]) is True  # nosec
        assert cl.is_command_safe(["openspec", "workset", "list"]) is True  # nosec
        assert cl.is_command_safe(["openspec", "explode"]) is False  # nosec


def test_openspec_workset_is_write_subcommand() -> None:
    """workset is classified as write for authorization gating; store is removed."""
    from src.utils import command_line_constants as constants

    assert "store" not in constants.OPENSPEC_WRITE_SUBCOMMANDS  # nosec
    assert "workset" in constants.OPENSPEC_WRITE_SUBCOMMANDS  # nosec
    assert "doctor" not in constants.OPENSPEC_WRITE_SUBCOMMANDS  # nosec
    assert "context" not in constants.OPENSPEC_WRITE_SUBCOMMANDS  # nosec
