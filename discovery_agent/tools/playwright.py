"""Tools for Playwright: run scripts and load best practices."""

import ipaddress
import json
import os
import re
import shutil
from pathlib import Path

from src.logging import get_logger
from src.tools.cloudflare_access import cf_access_headers_for_url
from src.tools.command_line_allowed_paths import _is_secret_env_var_name
from src.utils.command_line_allowed_paths import validate_path
from src.utils.command_line_constants import PLAYWRIGHT_TEST_PIN
from src.utils.routed_command import run_routed_command_blocking as run_routed_command
from src.utils.subprocess_env import (
    drop_execution_hijacking_env_vars,
    trusted_env_scope,
)

from ..config.settings import settings

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Network allowlist / SSRF guard
# ---------------------------------------------------------------------------
_SSRF_BLOCKED_HOSTS: frozenset[str] = frozenset(
    [
        "169.254.169.254",  # AWS/GCP instance metadata
        "metadata.google.internal",  # GCP metadata
        "metadata.internal",  # generic cloud metadata alias
        "localhost",
        "0.0.0.0",  # nosec
        "[::1]",
        "::1",
    ]
)

_RFC1918_NETWORKS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
]

# Deliberately not a secret-looking name so it passes the subprocess env filter
# (see src.tools.command_line_allowed_paths._is_secret_env_var_name).
_EXTRA_HTTP_HEADERS_ENV = "PERF_EXTRA_HTTP_HEADERS"

# Regex to find URL-like strings inside a script file for static analysis.
_URL_RE = re.compile(r"https?://([^/'\"\s]+)")


def _is_ssrf_host(host: str) -> bool:
    """Return ``True`` if *host* is a known SSRF target (metadata/RFC1918)."""
    host_lower = host.lower().split(":")[0]  # strip port
    if host_lower in _SSRF_BLOCKED_HOSTS:
        return True
    try:
        addr = ipaddress.ip_address(host_lower)
        return any(addr in net for net in _RFC1918_NETWORKS)
    except ValueError:
        return False


def _scan_script_for_ssrf(script_path: str) -> str:
    """Return an error string if the script targets a blocked host, else ''."""
    try:
        with open(script_path, encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except OSError:
        return ""

    for match in _URL_RE.finditer(content):
        host = match.group(1).split("/")[0]
        if _is_ssrf_host(host):
            logger.warning(
                "playwrightssrf_blocked_ssrf_target_found_in_script", host=host
            )
            return (
                f"Error: Script contains a URL targeting a blocked host '{host}'. "
                "Navigation to internal/metadata addresses is not permitted."
            )

    return ""


def _best_practices_path() -> Path:
    """Resolve absolute path to the Playwright best practices doc from settings.

    Returns:
        Absolute ``Path`` to the best practices markdown file, resolved
        relative to the repository root when the configured path is relative.

    """
    path_cfg = settings.PLAYWRIGHT_BEST_PRACTICES_PATH.strip()
    if not path_cfg:
        path_cfg = "docs/playwright/best_practices.md"
    p = Path(path_cfg)
    if p.is_absolute():
        return p
    # discovery_agent/tools/playwright.py -> discovery_agent -> repo root
    repo_root = Path(__file__).resolve().parent.parent.parent
    return (repo_root / path_cfg).resolve()


def load_playwright_best_practices(
    start_line: int = 1,
    max_lines: int | None = None,
) -> str:
    """Load the Playwright best practices document from the repository.

    Call this before creating or editing Playwright test scripts so generated
    code follows project conventions (locators, page objects, fixtures, etc.).

    Args:
        start_line: 1-based line number to start reading from. Default 1.
        max_lines: Maximum number of lines to read. None or 0 means no limit.
            Use for pagination if the doc is large.

    Returns:
        The file content as a string, or an empty string on error (path not
        allowed, file not found, or read error).

    """
    path = _best_practices_path()
    path_str = os.fspath(path)
    logger.info(
        f"load_playwright_best_practices: path='{path_str}', "
        f"start_line={start_line}, max_lines={max_lines}"
    )

    if not os.path.isfile(path_str):
        logger.warning("best_practices_file_not_found", path_str=path_str)
        return ""

    start_index = max(0, (start_line or 1) - 1)
    limit = max_lines if max_lines is not None and max_lines > 0 else None
    content_lines: list[str] = []

    try:
        with open(path_str, encoding="utf-8") as f:
            for i, line in enumerate(f):
                if i < start_index:
                    continue
                if limit is not None and len(content_lines) >= limit:
                    break
                content_lines.append(line)
    except OSError as e:
        logger.error("failed_to_read_best_practices_file", path_str=path_str, error=e)
        return ""

    return "".join(content_lines)


# Timeout for Playwright test run (seconds)
PLAYWRIGHT_RUN_TIMEOUT = 300
# Timeout for npm install (seconds)
NPM_INSTALL_TIMEOUT = 120
_PLAYWRIGHT_TEST_PINNED = f"@playwright/test@{PLAYWRIGHT_TEST_PIN}"


def _run_routed_playwright_cmd(
    cmd: list[str],
    *,
    cwd: str,
    env: dict[str, str] | None = None,
):
    """Run a Playwright/npm command via code-executor or hub CI local subprocess."""
    # `env` comes from _build_ci_env, which has already dropped every
    # execution-hijacking name. Mark the call so the model-facing allow-list
    # does not also apply and reject the product's own test variables.
    with trusted_env_scope():
        return run_routed_command(cmd, working_directory=cwd, env_vars=env)


def _build_ci_env(cwd: str) -> dict[str, str]:
    """Build a CI-equivalent environment for running Playwright tests.

    Merges the current process environment with:
    - ``CI=true`` so Playwright configs using ``headless: !!process.env.CI``
      run in headless mode without requiring a display server.
    - Variables from a ``.env`` file in ``cwd``, if one exists, so tests have
      access to ``TEST_PASSWORD``, ``MAILISK_API_KEY``, ``BASE_URL``, etc.
      ``clone_repository`` writes this file automatically with sensible defaults:
        CI=true
        MAILISK_API_KEY=<from os.environ>

    Process env takes highest precedence, then ``.env``, then ``CI=true`` —
    except that secret-named process-env vars (``OPENAI_*``, ``SLACK_*``,
    ``CF_ACCESS_*``, ``*_TOKEN``, ``*_KEY``, …) are dropped: the subprocess
    secret-name filter rejects the whole run when they are present. Test
    credentials on the allowlist (``TEST_PASSWORD``, ``MAILISK_API_KEY``) pass
    through. When the target site's ``BASE_URL`` hostname has a
    ``CF_ACCESS_DOMAIN_MAP`` entry, the resolved CF Access headers are added
    as JSON under ``PERF_EXTRA_HTTP_HEADERS`` for scripts to apply as
    ``extraHTTPHeaders``.

    Args:
        cwd: The working directory to look for a ``.env`` file in.

    Returns:
        A dictionary suitable for passing as ``env_vars`` to routed command execution.

    """
    env = {"CI": "true"}

    # Load .env file if present — simple KEY=VALUE parser, no shell expansion
    dotenv_path = os.path.join(cwd, ".env")
    if os.path.isfile(dotenv_path):
        try:
            with open(dotenv_path, encoding="utf-8") as f:
                for raw_line in f:
                    stripped = raw_line.strip()
                    if not stripped or stripped.startswith("#") or "=" not in stripped:
                        continue
                    key, _, value = stripped.partition("=")
                    key = key.strip()
                    value = value.strip().strip('"').strip("'")
                    if key:
                        env[key] = value
            logger.info("build_ci_env_loaded_env_from", dotenv_path=dotenv_path)
        except OSError as e:
            logger.warning(
                "build_ci_env_could_not_read_env_at", dotenv_path=dotenv_path, error=e
            )

    # Merge: process env overrides .env values — except secret-named vars
    # (OPENAI_*, SLACK_*, CF_ACCESS_*, *_TOKEN, *_KEY, ...), which the
    # subprocess secret-name filter rejects, dropping the whole run. The
    # .env-file values above are the repo's deliberate test credentials and
    # stay; allowlisted test credentials (TEST_PASSWORD, MAILISK_API_KEY) also
    # pass through.
    merged = dict(env)
    for name, value in os.environ.items():
        if _is_secret_env_var_name(name):
            continue
        merged[name] = value
    # Ensure CI=true is always set even if the real env has CI=false
    merged["CI"] = "true"

    # The CF Access map itself must never reach the script process (it is
    # secret-named and filtered above). Scripts instead get the
    # already-resolved Cloudflare Access headers for the target site
    # (BASE_URL) under a non-secret name; apply them as extraHTTPHeaders.
    # An explicit PERF_EXTRA_HTTP_HEADERS always wins.
    if not (merged.get(_EXTRA_HTTP_HEADERS_ENV) or "").strip():
        cf_headers = cf_access_headers_for_url(merged.get("BASE_URL", ""))
        if cf_headers:
            merged[_EXTRA_HTTP_HEADERS_ENV] = json.dumps(cf_headers)
            logger.info(
                "build_ci_env_cf_access_headers_injected",
                base_url=merged.get("BASE_URL", ""),
            )

    # Final gate: both sources above are untrusted for this purpose — the repo's
    # own .env file is attacker-controlled on a hostile clone, and os.environ
    # carries PATH/PYTHONPATH/NODE_OPTIONS-style names that would hijack the
    # test run.
    #
    # A deny-list, not the allow-list used for model-supplied env_vars: a
    # product's test suite legitimately needs DATABASE_URL, NEXTAUTH_URL,
    # ADMIN_EMAIL and whatever else that repo defines, and no allow-list can
    # enumerate them. Dropping only the names that redirect execution keeps
    # those runs working while still blocking the hijack.
    filtered, dropped = drop_execution_hijacking_env_vars(merged)
    if dropped:
        logger.warning(
            "build_ci_env_dropped_execution_hijacking_env_vars", names=dropped
        )
    return filtered


def _validate_playwright_inputs(
    sanitized_script: str, working_directory: str | None
) -> tuple[str, str, str]:
    """Resolve and validate working directory and script path.

    Args:
        sanitized_script: Pre-sanitised relative or absolute path to the
            Playwright script file.
        working_directory: Optional working directory path. Defaults to the
            current working directory when ``None``.

    Returns:
        A 3-tuple of ``(error_message, cwd, resolved_script)``.  On success
        ``error_message`` is an empty string; on failure ``cwd`` and
        ``resolved_script`` are empty strings.

    """
    if working_directory is None:
        cwd = os.getcwd()
    else:
        wd = working_directory.strip()
        if not validate_path(wd):
            logger.error("working_directory_failed_validation", wd=wd)
            return (
                "Error: Working directory is not allowed or failed security validation.",
                "",
                "",
            )
        cwd = os.path.abspath(wd)
        if not os.path.isdir(cwd):
            return (
                f"Error: Working directory does not exist or is not a directory: {cwd}",
                "",
                "",
            )

    if os.path.isabs(sanitized_script):
        resolved = os.path.normpath(sanitized_script)
    else:
        resolved = os.path.normpath(os.path.join(cwd, sanitized_script))
    if not validate_path(resolved):
        logger.error("script_path_failed_validation", resolved=resolved)
        return (
            "Error: Script path is not allowed or failed security validation.",
            "",
            "",
        )
    if not os.path.isfile(resolved):
        return f"Error: Script path is not a file or does not exist: {resolved}", "", ""
    return "", cwd, resolved


def _playwright_test_dep_spec(cwd: str) -> str | None:
    """Return the ``@playwright/test`` version spec from package.json, or None."""
    package_json = os.path.join(cwd, "package.json")
    try:
        with open(package_json, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    deps: dict = {}
    for key in ("dependencies", "devDependencies"):
        block = data.get(key)
        if isinstance(block, dict):
            deps.update(block)
    spec = deps.get("@playwright/test")
    return spec if isinstance(spec, str) else None


def _installed_playwright_test_version(cwd: str) -> str | None:
    """Return the installed ``@playwright/test`` version, or None."""
    path = os.path.join(cwd, "node_modules", "@playwright", "test", "package.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) else None


def _pin_playwright_test(cwd: str) -> str:
    """Force exact ``@playwright/test@1.61.0`` when the project depends on it.

    TestMu's server env does not support 1.62.x yet; caret ranges like
    ``^1.61.0`` resolve to 1.62. ``--save-exact`` rewrites package.json so SDK
    runs pick up the pin too.
    """
    spec = _playwright_test_dep_spec(cwd)
    if spec is None:
        return ""
    if (
        spec == PLAYWRIGHT_TEST_PIN
        and _installed_playwright_test_version(cwd) == PLAYWRIGHT_TEST_PIN
    ):
        return ""

    cmd = ["npm", "install", "--save-exact", _PLAYWRIGHT_TEST_PINNED]
    logger.info("pinning_playwright_test_in", cwd=cwd, pin=PLAYWRIGHT_TEST_PIN)
    pin_result = _run_routed_playwright_cmd(cmd, cwd=cwd)
    if pin_result.returncode == 124:
        return f"Error: npm install timed out after {NPM_INSTALL_TIMEOUT} seconds."
    if pin_result.returncode == 127:
        return "Error: npm not found. Ensure Node.js is installed."
    if pin_result.returncode != 0:
        err = pin_result.stderr or pin_result.stdout or "Unknown error"
        logger.warning("failed_to_pin_playwright_test", cwd=cwd, error=err)
        return (
            f"Error: failed to pin @playwright/test@{PLAYWRIGHT_TEST_PIN} "
            f"(exit code {pin_result.returncode}).\n{err}"
        )
    return ""


def _ensure_npm_dependencies(cwd: str) -> str:
    package_json = os.path.join(cwd, "package.json")
    if not os.path.isfile(package_json):
        return ""

    # npm writes node_modules/.package-lock.json as a completion marker after a
    # successful install. If it exists the dependencies are already in place —
    # skip reinstall to avoid wiping and re-downloading on every tool call.
    node_modules = os.path.join(cwd, "node_modules")
    if os.path.isfile(os.path.join(node_modules, ".package-lock.json")):
        logger.info("node_modules_already_installed_at_skipping", cwd=cwd)
        return _pin_playwright_test(cwd)

    has_lock = os.path.isfile(os.path.join(cwd, "package-lock.json")) or os.path.isfile(
        os.path.join(cwd, "npm-shrinkwrap.json")
    )

    if has_lock:
        # `npm ci` always wipes node_modules before installing, guaranteeing a
        # clean state and avoiding ENOTEMPTY errors from partially-extracted
        # packages left by a previous failed run.
        cmd = ["npm", "ci"]
    else:
        # No lock file — fall back to `npm install`, but first remove any stale
        # node_modules to prevent ENOTEMPTY / ENOENT errors during extraction.
        if os.path.isdir(node_modules):
            try:
                shutil.rmtree(node_modules)
                logger.info(
                    "removed_stale_node_modules_at_before_npm_install",
                    node_modules=node_modules,
                )
            except OSError as e:
                logger.warning(
                    "could_not_remove_node_modules_at",
                    node_modules=node_modules,
                    error=e,
                )
        cmd = ["npm", "install"]

    logger.info(
        "running_in_working_directory_for_project_dependencies", join=" ".join(cmd)
    )
    install_result = _run_routed_playwright_cmd(cmd, cwd=cwd)
    if install_result.returncode == 124:
        return f"Error: npm install timed out after {NPM_INSTALL_TIMEOUT} seconds."
    if install_result.returncode == 127:
        return "Error: npm not found. Ensure Node.js is installed."
    if install_result.returncode != 0:
        err = install_result.stderr or install_result.stdout or "Unknown error"
        logger.warning("failed_in", join=" ".join(cmd), cwd=cwd, error=err)
        return (
            f"Error: npm install failed in project directory (exit code {install_result.returncode}). "
            f"Cannot run Playwright without project dependencies.\n{err}"
        )
    return _pin_playwright_test(cwd)


def _resolve_cwd(working_directory: str | None) -> tuple[str, str]:
    """Validate and resolve working directory to an absolute path.

    Args:
        working_directory: Optional directory path to resolve. Defaults to the
            current working directory when ``None``.

    Returns:
        A 2-tuple of ``(error_message, cwd)``. On success ``error_message`` is
        an empty string; on failure ``cwd`` is an empty string.

    """
    if working_directory is None:
        return "", os.getcwd()
    wd = working_directory.strip()
    if not validate_path(wd):
        logger.error("working_directory_failed_validation", wd=wd)
        return (
            "Error: Working directory is not allowed or failed security validation.",
            "",
        )
    cwd = os.path.abspath(wd)
    if not os.path.isdir(cwd):
        return (
            f"Error: Working directory does not exist or is not a directory: {cwd}",
            "",
        )
    return "", cwd


def test_run(working_directory: str | None = None) -> str:
    """Run the entire Playwright test suite and return structured results.

    Executes ``npx playwright test`` with no file argument, running all spec
    files found by the Playwright configuration in ``working_directory``.
    Use this to discover which tests are passing and failing across the full
    suite before deciding which individual test to debug.

    Unlike ``run_playwright_script``, no ``script_path`` is required — every
    spec file in the project is executed.

    Args:
        working_directory: Directory containing ``playwright.config.ts`` and
            ``package.json``. Defaults to the current working directory if not
            provided. Must pass path validation.

    Returns:
        Structured summary: pass/fail/skip counts, duration, and the list of
        failing test names. Returns an error string on validation or runtime
        failure.

    """
    cwd_err, cwd = _resolve_cwd(working_directory)
    if cwd_err:
        return cwd_err

    npm_error = _ensure_npm_dependencies(cwd)
    if npm_error:
        return npm_error

    cmd = ["npx", "playwright", "test", "--reporter=list"]
    logger.info("test_run_executing_in_cwd", join=" ".join(cmd), cwd=cwd)

    result = _run_routed_playwright_cmd(cmd, cwd=cwd, env=_build_ci_env(cwd))
    if result.returncode == 124:
        logger.error("test_run_timed_out")
        return f"Error: Test suite timed out after {PLAYWRIGHT_RUN_TIMEOUT} seconds."
    if result.returncode == 127:
        logger.error("test_run_npx_or_playwright_not_found")
        return "Error: npx or Playwright not found. Ensure Node.js and Playwright are installed."

    stdout = result.stdout.strip() if result.stdout else ""
    stderr = result.stderr.strip() if result.stderr else ""
    combined_output = "\n".join(filter(None, [stdout, stderr]))
    summary = _parse_playwright_summary(combined_output)

    if result.returncode == 0:
        has_skipped = (summary.get("skipped") or 0) > 0
        if has_skipped:
            logger.info(
                f"test_run: suite completed with skipped tests (do not push). "
                f"passed={summary['passed']}, skipped={summary['skipped']}, "
                f"duration={summary['duration']}"
            )
            return _format_skipped_output(summary)
        logger.info(
            f"test_run: suite passed. "
            f"passed={summary['passed']}, skipped={summary['skipped']}, "
            f"duration={summary['duration']}"
        )
        return _format_success_output(summary)

    logger.warning("test_run_suite_failed_exit_code", returncode=result.returncode)
    return _format_failure_output(result.returncode, summary, combined_output)


def test_debug(
    script_path: str,
    working_directory: str | None = None,
) -> str:
    """Run a single failing Playwright test with full verbose output for debugging.

    Executes ``npx playwright test <script_path> --reporter=list`` and returns
    the complete stdout and stderr untruncated, including:

    - Step-by-step test execution log
    - Stack traces for each failure
    - Assertion diffs (``Expected:`` / ``Received:``)
    - Exact file path and line number of each failing assertion

    Use this after ``test_run`` identifies a failing test to understand the
    root cause before editing the test file.

    Unlike ``run_playwright_script`` (which returns a brief summary),
    ``test_debug`` intentionally returns the full raw output so the healer
    has enough information to diagnose selector changes, timing issues, and
    assertion mismatches.

    Args:
        script_path: Path to the failing ``.spec.ts`` file (absolute or
            relative to ``working_directory``). Must pass path validation.
        working_directory: Directory containing ``playwright.config.ts``.
            Defaults to the current working directory if not provided.

    Returns:
        The complete raw test output on both success and failure. Returns an
        error string on validation or runtime failure.

    """
    sanitized_script = script_path.strip()
    logger.info(
        f"test_debug: script_path='{sanitized_script}', "
        f"working_directory='{working_directory}'"
    )

    setup_error, cwd, resolved_script = _validate_playwright_inputs(
        sanitized_script, working_directory
    )
    if setup_error:
        return setup_error

    npm_error = _ensure_npm_dependencies(cwd)
    if npm_error:
        return npm_error

    cmd = ["npx", "playwright", "test", resolved_script, "--reporter=list"]
    logger.info("test_debug_executing_in_cwd", join=" ".join(cmd), cwd=cwd)

    result = _run_routed_playwright_cmd(cmd, cwd=cwd, env=_build_ci_env(cwd))
    if result.returncode == 124:
        logger.error("test_debug_timed_out")
        return f"Error: Test timed out after {PLAYWRIGHT_RUN_TIMEOUT} seconds."
    if result.returncode == 127:
        logger.error("test_debug_npx_or_playwright_not_found")
        return "Error: npx or Playwright not found. Ensure Node.js and Playwright are installed."

    stdout = result.stdout.strip() if result.stdout else ""
    stderr = result.stderr.strip() if result.stderr else ""
    combined_output = "\n".join(filter(None, [stdout, stderr]))

    status = (
        "passed"
        if result.returncode == 0
        else f"failed (exit code {result.returncode})"
    )
    logger.info("test_debug", status=status)

    header = f"Test {status}:\n"
    return header + (combined_output or "(no output)")


def run_playwright_script(
    script_path: str,
    working_directory: str | None = None,
    debug: bool = False,
) -> str:
    """Run a Playwright test script and return success or the error output.

    Executes `npx playwright test <script_path>` in the given working directory.
    The script_path must point to a Playwright test file (e.g. .spec.ts, .spec.js).
    Paths are validated against allowed directories; only paths under configured
    allowed paths or the system temp directory are permitted.

    Args:
        script_path: Path to the Playwright test script file (absolute or relative
            to working_directory). Must pass path validation and exist as a file.
        working_directory: Optional directory to run the command in (e.g. project
            root where node_modules/playwright is installed). If not set, current
            working directory is used. Must pass path validation if provided.
        debug: When True, enables verbose debug output. Switches to
            ``--reporter=list`` for step-by-step execution logs and sets
            ``DEBUG=pw:api`` in the subprocess environment to expose low-level
            Playwright API calls (selector resolution, timeouts, network, etc.).
            On failure the full raw output is returned untruncated, including
            stack traces, assertion diffs, and exact file/line numbers. On
            success the raw output is appended for traceability. Defaults to
            False for backward-compatible summarised output.

    Cloudflare Access: when the target site's ``BASE_URL`` hostname has a
    ``CF_ACCESS_DOMAIN_MAP`` entry, the resolved
    ``CF-Access-Client-Id`` / ``CF-Access-Client-Secret`` headers are provided
    to the script as JSON in the ``PERF_EXTRA_HTTP_HEADERS`` env var — apply
    them as ``extraHTTPHeaders`` on the browser context. The secret values must
    never be printed or persisted.

    Returns:
        On success: summary line with pass/skip counts, duration, and test names.
            In debug mode, the full raw output is appended.
        On failure: failure summary with counts, failed test names, and raw output.
            In debug mode, the full raw output is returned untruncated.

    """
    sanitized_script = script_path.strip()
    logger.info(
        f"run_playwright_script: script_path='{sanitized_script}', "
        f"working_directory='{working_directory}', debug={debug}"
    )

    setup_error, cwd, resolved_script = _validate_playwright_inputs(
        sanitized_script, working_directory
    )
    if setup_error:
        return setup_error

    npm_error = _ensure_npm_dependencies(cwd)
    if npm_error:
        return npm_error

    # Static SSRF scan: reject scripts that navigate to metadata/RFC1918 hosts.
    ssrf_error = _scan_script_for_ssrf(resolved_script)
    if ssrf_error:
        return ssrf_error

    reporter = "--reporter=list" if debug else "--reporter=line"
    cmd = ["npx", "playwright", "test", resolved_script, reporter]
    env = _build_ci_env(cwd)
    if debug:
        env["DEBUG"] = "pw:api"
    logger.info("executing_in_cwd_debug", join=" ".join(cmd), cwd=cwd, debug=debug)

    result = _run_routed_playwright_cmd(cmd, cwd=cwd, env=env)
    if result.returncode == 124:
        logger.error("playwright_run_timed_out")
        return f"Error: Playwright script timed out after {PLAYWRIGHT_RUN_TIMEOUT} seconds."
    if result.returncode == 127:
        logger.error("npx_or_playwright_not_found")
        return (
            "Error: npx or Playwright not found. Ensure Node.js and Playwright are installed "
            f"(e.g. npm install --save-exact {_PLAYWRIGHT_TEST_PINNED} && npx playwright install)."
        )

    stdout = result.stdout.strip() if result.stdout else ""
    stderr = result.stderr.strip() if result.stderr else ""
    combined_output = "\n".join(filter(None, [stdout, stderr]))

    summary = _parse_playwright_summary(combined_output)

    if result.returncode == 0:
        has_skipped = (summary.get("skipped") or 0) > 0
        if has_skipped:
            logger.info(
                f"Playwright script completed with skipped tests (do not push). "
                f"passed={summary['passed']}, skipped={summary['skipped']}, "
                f"duration={summary['duration']}"
            )
            base = _format_skipped_output(summary)
        else:
            logger.info(
                f"Playwright script completed successfully. "
                f"passed={summary['passed']}, skipped={summary['skipped']}, "
                f"duration={summary['duration']}"
            )
            base = _format_success_output(summary)
        return (
            f"{base}\n\nDebug output:\n{combined_output or '(no output)'}"
            if debug
            else base
        )

    logger.warning("playwright_script_failed", returncode=result.returncode)
    return (
        f"Test failed (exit code {result.returncode}):\n{combined_output or '(no output)'}"
        if debug
        else _format_failure_output(result.returncode, summary, combined_output)
    )


def _format_skipped_output(summary: dict) -> str:
    """Format output when tests ran but some were skipped — do not push.

    Args:
        summary: Parsed summary dict from ``_parse_playwright_summary`` with
            keys ``passed``, ``skipped``, ``duration``, and ``test_names``.

    Returns:
        Human-readable multi-line string advising that skipped tests should be
        resolved before pushing.

    """
    lines = [
        "Playwright script completed with skipped tests — do not push.",
        "Resolve or fix skipped tests before pushing.",
    ]
    counts = []
    if summary["passed"] is not None:
        counts.append(f"{summary['passed']} passed")
    if summary["skipped"] is not None:
        counts.append(f"{summary['skipped']} skipped")
    if summary["duration"]:
        counts.append(summary["duration"])
    if counts:
        lines.append(f"Results: {', '.join(counts)}")
    if summary["test_names"]:
        lines.append("Tests run:")
        lines.extend(f"  ✓ {name}" for name in summary["test_names"])
    return "\n".join(lines)


def _format_success_output(summary: dict) -> str:
    """Format a human-readable success message from a parsed Playwright summary.

    Args:
        summary: Parsed summary dict from ``_parse_playwright_summary`` with
            keys ``passed``, ``skipped``, ``duration``, and ``test_names``.

    Returns:
        Human-readable multi-line string confirming all tests passed with
        optional count and duration information.

    """
    lines = ["Playwright script ran successfully."]
    counts = []
    if summary["passed"] is not None:
        counts.append(f"{summary['passed']} passed")
    if summary["skipped"] is not None:
        counts.append(f"{summary['skipped']} skipped")
    if summary["duration"]:
        counts.append(summary["duration"])
    if counts:
        lines.append(f"Results: {', '.join(counts)}")
    if summary["test_names"]:
        lines.append("Tests run:")
        lines.extend(f"  ✓ {name}" for name in summary["test_names"])
    return "\n".join(lines)


def _format_failure_output(exit_code: int, summary: dict, raw_output: str) -> str:
    """Format a human-readable failure message from a parsed Playwright summary.

    Args:
        exit_code: The non-zero exit code returned by the Playwright process.
        summary: Parsed summary dict from ``_parse_playwright_summary`` with
            keys ``failed``, ``passed``, ``skipped``, ``duration``, and
            ``failed_names``.
        raw_output: Raw combined stdout/stderr from the Playwright run,
            appended to the output when non-empty.

    Returns:
        Human-readable multi-line string describing which tests failed with
        count, names, and raw output.

    """
    lines = [f"Playwright script failed (exit code {exit_code}):"]
    counts = []
    if summary["failed"] is not None:
        counts.append(f"{summary['failed']} failed")
    if summary["passed"] is not None:
        counts.append(f"{summary['passed']} passed")
    if summary["skipped"] is not None:
        counts.append(f"{summary['skipped']} skipped")
    if summary["duration"]:
        counts.append(summary["duration"])
    if counts:
        lines.append(f"Results: {', '.join(counts)}")
    if summary["failed_names"]:
        lines.append("Failed tests:")
        lines.extend(f"  ✗ {name}" for name in summary["failed_names"])
    if raw_output:
        lines.append(f"\nOutput:\n{raw_output}")
    return "\n".join(lines)


def _parse_playwright_summary(output: str) -> dict:
    """Parse Playwright test runner output and extract structured results.

    Handles the line reporter format and the summary line formats produced by
    ``npx playwright test --reporter=line``.

    Args:
        output: Raw stdout/stderr string from the Playwright process.

    Returns:
        Dict with keys:
            - ``passed`` (int | None): number of passing tests.
            - ``failed`` (int | None): number of failing tests.
            - ``skipped`` (int | None): number of skipped tests.
            - ``duration`` (str | None): total run duration string.
            - ``test_names`` (list[str]): names of passing tests.
            - ``failed_names`` (list[str]): names of failing tests.

    """
    summary: dict = {
        "passed": None,
        "failed": None,
        "skipped": None,
        "duration": None,
        "test_names": [],
        "failed_names": [],
    }

    # Summary line patterns:
    # "  5 passed (12s)"
    # "  2 failed, 3 passed (8s)"
    # "  1 skipped"
    # "  1 passed, 2 skipped (3s)"
    passed_re = re.compile(r"(\d+)\s+passed")
    failed_re = re.compile(r"(\d+)\s+failed")
    skipped_re = re.compile(r"(\d+)\s+skipped")
    duration_re = re.compile(r"\((\d+(?:\.\d+)?(?:ms|s|m))\)")

    # Individual test result lines from --reporter=line:
    # "  ✓ test name  (NNNms)"  or  "  ✗ test name"  or  "  × test name"
    # Also plain text variants: "[chromium] › file.spec.ts:10:5 › test name"
    passed_test_re = re.compile(r"(?:✓|√)\s+(.+?)(?:\s+\(\d+(?:ms|s)\))?$")
    failed_test_re = re.compile(r"(?:✗|×|✘|FAILED)\s+(.+?)(?:\s+\(\d+(?:ms|s)\))?$")
    # Playwright line reporter: "  × suite > test" or "[chromium] › ...› test name"
    bracket_test_re = re.compile(
        r"\[(?:chromium|firefox|webkit)\]\s+›\s+.+›\s+(.+?)(?:\s+\(\d+\w+\))?$"
    )

    for line in output.splitlines():
        stripped = line.strip()

        m = passed_re.search(stripped)
        if m and ("passed" in stripped):
            summary["passed"] = int(m.group(1))
        m = failed_re.search(stripped)
        if m and ("failed" in stripped):
            summary["failed"] = int(m.group(1))
        m = skipped_re.search(stripped)
        if m and ("skipped" in stripped):
            summary["skipped"] = int(m.group(1))
        m = duration_re.search(stripped)
        if m and summary["duration"] is None:
            summary["duration"] = m.group(1)

        m = passed_test_re.search(stripped)
        if m:
            summary["test_names"].append(m.group(1).strip())
            continue
        m = failed_test_re.search(stripped)
        if m:
            summary["failed_names"].append(m.group(1).strip())
            continue
        m = bracket_test_re.search(stripped)
        if m:
            name = m.group(1).strip()
            if name not in summary["test_names"]:
                summary["test_names"].append(name)

    return summary
