"""GitHub tools for the Web Quality Automation Engineer."""

import ast
import json
import mimetypes
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Optional

import httpx

from src.logging import get_logger
from src.tools.authz import require_access
from src.tools.command_line_allowed_paths import command_failed as _command_failed
from src.tools.command_line_allowed_paths import run_command_blocking as run_command
from src.tools.executor_client import call_executor_file_op, run_sync
from src.tools.file_system_common import executor_session_for_path, read_file_bytes
from src.tools.github_write_allowed_paths import (
    _is_git_work_tree,
    _switch_branch_with_runner,
    detect_default_branch,
    get_repository_default_branch,
    same_base_and_head_error,
    session_clone_paths,
    should_resolve_default_base,
)
from src.utils import github_app_auth
from src.utils.ci_shell_routing import apply_ci_shell_routing
from src.utils.ephemeral_tooling_paths import (
    resolve_adk_media_disk_path,
    unwrap_agent_file_path,
)
from src.utils.github import (
    append_pull_request_creator_attribution,
    to_https_repo_url,
    validate_github_organization,
)
from src.utils.session_workspace import current_session_name, current_session_workspace
from supabase import create_client

from ..config.settings import settings

logger = get_logger(__name__)


def _normalize_issue_search(search: str) -> str:
    """Trim and collapse whitespace for stable Search API / ledger keys."""
    return " ".join(search.split())


def _coerce_str_list(value: object) -> list[str] | None:
    """Normalize LLM/ADK list args to ``list[str]``.

    Gemini/ADK often serializes ARRAY tool params as a bare string, a JSON
    array string, a Python-literal list, a comma-separated string, a nested
    list, or a dict encoding of a list. GitHub's issues API 422s unless
    ``assignees`` / ``labels`` are a JSON array of strings.
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text[0] in "[{":
            parsed: object | None
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                try:
                    parsed = ast.literal_eval(text)
                except (ValueError, SyntaxError):
                    parsed = None
            if parsed is not None and parsed != text:
                return _coerce_str_list(parsed)
        return [part.strip() for part in text.split(",") if part.strip()] or None
    if isinstance(value, dict):
        if "items" in value:
            return _coerce_str_list(value["items"])
        ident = value.get("login") or value.get("name")
        if ident is not None:
            return _coerce_str_list(ident)
        keys = list(value.keys())
        if keys and all(str(k).isdigit() for k in keys):
            ordered = [value[k] for k in sorted(keys, key=lambda k: int(str(k)))]
            return _coerce_str_list(ordered)
        return None
    if isinstance(value, list | tuple):
        out: list[str] = []
        for item in value:
            out.extend(_coerce_str_list(item) or [])
        return out or None
    text = str(value).strip()
    return [text] if text else None


def _is_bug_search_evidence_path(resolved: Path) -> bool:
    """True when path is under the bound session workspace bug-search evidence dir."""
    workspace = current_session_workspace()
    if not workspace:
        return False
    try:
        resolved.relative_to(Path(workspace).resolve())
    except ValueError:
        return False
    posix = resolved.as_posix()
    return "/bug-search/" in posix and "/audit/evidence/" in posix


def _resolve_screenshot_local_path(file_path: str) -> Path:
    """Map tool-result paths (``/browser-media/...``, ``FILE:``) to on-disk files."""
    disk = resolve_adk_media_disk_path(file_path)
    if disk:
        return Path(disk)
    return Path(unwrap_agent_file_path(file_path)).resolve()


def _is_allowed_screenshot_path(resolved: Path) -> bool:
    """Return True if resolved path is under an allowed screenshot root."""
    for root in (
        Path(settings.BROWSER_MEDIA_PATH).resolve(),
        Path("/tmp").resolve(),  # nosec B108 — matches browser savePath boundary
    ):
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return _is_bug_search_evidence_path(resolved)


def _run_shell_command(
    command: list[str],
    working_directory: str | None = None,
    input_text: str | None = None,
    env_vars: dict[str, str] | None = None,
) -> str:
    """Run git/gh via shared shell routing (executor or hub CI strict local)."""
    apply_ci_shell_routing()
    return run_command(command, working_directory, input_text, env_vars)


_GITHUB_ISSUE_URL_RE = re.compile(
    r"https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/issues/(?P<number>\d+)"
)


def _github_api_base_url() -> str:
    return settings.GITHUB_API_BASE_URL.rstrip("/")


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": settings.GITHUB_API_VERSION,
    }


def _format_issue_created_response(repository: str, stdout: str) -> str:
    """Return structured JSON for a successfully created issue."""
    url = stdout.strip()
    match = _GITHUB_ISSUE_URL_RE.search(url)
    if match:
        owner = match.group("owner")
        repo = match.group("repo")
        issue_number = int(match.group("number"))
        html_url = (
            url
            if url.startswith("http")
            else f"https://github.com/{owner}/{repo}/issues/{issue_number}"
        )
        return json.dumps(
            {
                "issue_number": issue_number,
                "html_url": html_url,
                "repository": f"{owner}/{repo}",
            }
        )
    return json.dumps(
        {
            "issue_number": None,
            "html_url": url,
            "repository": repository,
        }
    )


def _github_issue_to_tool_json(issue: dict) -> dict:
    """Map GitHub REST issue payloads to the gh-cli JSON shape used by prompts."""
    return {
        "number": issue.get("number"),
        "title": issue.get("title"),
        "state": issue.get("state"),
        "state_reason": issue.get("state_reason"),
        "body": issue.get("body"),
        "labels": [
            {
                "name": label.get("name"),
                "color": label.get("color"),
                "description": label.get("description"),
            }
            for label in issue.get("labels", [])
            if isinstance(label, dict)
        ],
        "assignees": [
            {"login": assignee.get("login")}
            for assignee in issue.get("assignees", [])
            if isinstance(assignee, dict)
        ],
        "author": {"login": (issue.get("user") or {}).get("login")},
        "createdAt": issue.get("created_at"),
        "updatedAt": issue.get("updated_at"),
        "url": issue.get("html_url") or issue.get("url"),
        "html_url": issue.get("html_url") or issue.get("url"),
    }


def _github_comments_to_tool_json(comments: list[dict]) -> list[dict]:
    return [
        {
            "author": {"login": (comment.get("user") or {}).get("login")},
            "body": comment.get("body"),
            "createdAt": comment.get("created_at"),
            "updatedAt": comment.get("updated_at"),
            "url": comment.get("html_url") or comment.get("url"),
        }
        for comment in comments
    ]


def _clone_parent_directory(https_repo_url: str) -> tuple[str | None, str, str]:
    """Return ``(session_name, parent_dir, repo_path)`` for a session-stable clone."""
    session_name = current_session_name()
    stable = session_clone_paths(https_repo_url)
    if session_name and stable:
        parent_dir, repo_path = stable
        return session_name, parent_dir, repo_path
    parent_dir = tempfile.mkdtemp(prefix="github_tools_")
    repo_name = https_repo_url.rstrip("/").split("/")[-1].removesuffix(".git") or "repo"
    return None, parent_dir, os.path.join(parent_dir, repo_name)


def _cleanup_clone_dest(
    session_name: str | None, dest: str, *, ephemeral_parent: bool
) -> None:
    if session_name:
        call_executor_file_op("rmtree", {"session_name": session_name, "path": dest})
        return
    if ephemeral_parent:
        shutil.rmtree(os.path.dirname(dest), ignore_errors=True)
    else:
        shutil.rmtree(dest, ignore_errors=True)


def _has_playwright_dir(repo_path: str, session_name: str | None) -> bool:
    """Return True when the clone has a ``playwright/`` directory."""
    playwright_dir = os.path.join(repo_path, "playwright")
    if session_name:
        result = call_executor_file_op(
            "list",
            {"session_name": session_name, "path": playwright_dir},
        )
        return "error" not in result
    return os.path.isdir(playwright_dir)


def _write_one_env_file(
    env_file_path: str, env_content: str, session_name: str | None
) -> None:
    """Write a single env file via executor or local temp path."""
    if session_name:
        result = call_executor_file_op(
            "write",
            {
                "session_name": session_name,
                "path": env_file_path,
                "content": env_content,
            },
        )
        if "error" in result:
            logger.warning(
                "failed_to_write_env_file_on_executor",
                path=env_file_path,
                error=result["error"],
            )
        else:
            logger.info("written_env_file_into_cloned_repository", path=env_file_path)
        return

    _tmp_real = os.path.realpath(tempfile.gettempdir())
    _file_real = os.path.realpath(env_file_path)
    if not (_file_real == _tmp_real or _file_real.startswith(_tmp_real + os.sep)):
        logger.error("refusing_to_write_secrets_into_env_repo_path_is_outside_the_")
        return
    os.makedirs(os.path.dirname(env_file_path), exist_ok=True)
    with open(env_file_path, "w") as env_file:
        env_file.write(env_content)
    logger.info("written_env_file_into_cloned_repository", path=env_file_path)


def _resolve_playwright_base_url(*, for_staging: bool) -> str | None:
    """Resolve ``BASE_URL`` for a clone env file without inventing a wrong target.

    Precedence: operator ``BASE_URL`` env (all files) →
    ``DISCOVERY_STAGING_BASE_URL`` / ``DISCOVERY_PRODUCTION_BASE_URL``.
    When the matching setting is unset, omit ``BASE_URL`` and warn so runs fail
    loudly instead of silently hitting the wrong site.
    """
    override = (os.environ.get("BASE_URL") or "").strip()
    if override:
        return override
    if for_staging:
        staging = (settings.DISCOVERY_STAGING_BASE_URL or "").strip()
        if staging:
            return staging
        logger.warning(
            "DISCOVERY_STAGING_BASE_URL unset; omitting BASE_URL from "
            "playwright/.env.staging so staging runs fail loudly instead of "
            "silently testing production"
        )
        return None
    production = (settings.DISCOVERY_PRODUCTION_BASE_URL or "").strip()
    if production:
        return production
    logger.warning(
        "DISCOVERY_PRODUCTION_BASE_URL unset; omitting BASE_URL from clone "
        ".env / playwright/.env.production — set BASE_URL or "
        "DISCOVERY_PRODUCTION_BASE_URL, or pass BASE_URL via SDK env_vars"
    )
    return None


def _playwright_env_content(base_url: str | None) -> str:
    mailisk_api_key = os.environ.get("MAILISK_API_KEY", "")
    test_password = os.environ.get("TEST_PASSWORD", "")
    testmu_username = os.environ.get("TESTMU_USERNAME", "")
    testmu_access_key = os.environ.get("TESTMU_ACCESS_KEY", "")
    lines = [
        "CI=true",
        f"MAILISK_API_KEY={mailisk_api_key}",
        f"TEST_PASSWORD={test_password}",
        f"TESTMU_USERNAME={testmu_username}",
        f"TESTMU_ACCESS_KEY={testmu_access_key}",
        f"LT_USERNAME={testmu_username}",
        f"LT_ACCESS_KEY={testmu_access_key}",
        f"LAMBDATEST_USERNAME={testmu_username}",
        f"LAMBDATEST_ACCESS_KEY={testmu_access_key}",
    ]
    if base_url:
        lines.append(f"BASE_URL={base_url}")
    return "\n".join(lines) + "\n"


def _write_playwright_env_file(repo_path: str, session_name: str | None) -> None:
    """Write CI-oriented ``.env`` defaults into a freshly cloned Playwright repo.

    Always writes repo-root ``.env``. When ``playwright/`` exists (home-app layout),
    also writes ``playwright/.env.staging`` and ``playwright/.env.production`` so
    ``TEST_ENV``-based configs load without agent ``write_file`` (blocked for ``.env*``).

    Staging and production files resolve ``BASE_URL`` independently so a staging
    run never silently hits production.
    """
    if not os.environ.get("TEST_PASSWORD"):
        logger.warning(
            "TEST_PASSWORD env var is not set; .env will be written without a test password. "
            "Set TEST_PASSWORD in the environment before running test workflows."
        )

    prod_url = _resolve_playwright_base_url(for_staging=False)
    writes = [(os.path.join(repo_path, ".env"), prod_url)]
    if _has_playwright_dir(repo_path, session_name):
        playwright_dir = os.path.join(repo_path, "playwright")
        writes.extend(
            [
                (
                    os.path.join(playwright_dir, ".env.staging"),
                    _resolve_playwright_base_url(for_staging=True),
                ),
                (os.path.join(playwright_dir, ".env.production"), prod_url),
            ]
        )

    for env_file_path, base_url in writes:
        _write_one_env_file(
            env_file_path, _playwright_env_content(base_url), session_name
        )


def clone_repository(repo_url: str, depth: int = 1, branch: str | None = None) -> str:
    """Clones the upstream repository directly into a new temporary directory using git and returns the path. Always clones fresh.

    Args:
        repo_url: HTTPS repository URL (e.g. ``https://github.com/org/repo.git``).
            SSH URLs and ``owner/repo`` shorthand are normalized to HTTPS.
        depth: Clone depth (default: 1 for shallow clone). Set to 0 for full clone, or higher values for limited history.
        branch: The specific branch to clone (optional). If not specified, clones the default branch.

    Returns:
        The full path to the cloned repository (including the repo folder name)

    Raises:
        Exception: If the clone operation fails or organization validation fails

    Example:
        # Shallow clone (faster, default)
        path = clone_repository("https://github.com/org/repo.git")

        # Full clone with complete history
        path = clone_repository("https://github.com/org/repo.git", depth=0)

        # Clone with last 10 commits
        path = clone_repository("https://github.com/org/repo.git", depth=10)

        # Clone a specific branch
        path = clone_repository("https://github.com/org/repo.git", branch="feature-branch")

        # Clone a specific branch with depth
        path = clone_repository("https://github.com/org/repo.git", depth=10, branch="feature-branch")

    """
    https_repo_url = to_https_repo_url(repo_url)

    # Validate GitHub organization before cloning
    if not validate_github_organization(https_repo_url):
        error_msg = f"Repository organization validation failed for '{https_repo_url}'. Only repositories from allowed organizations can be cloned."
        logger.error("error", message=error_msg)
        raise Exception(error_msg)

    session_name, parent_dir, repo_path = _clone_parent_directory(https_repo_url)
    ephemeral_parent = session_name is None

    depth_info = f" (depth={depth})" if depth > 0 else " (full clone)"
    branch_info = f" (branch={branch})" if branch else ""
    reused = _is_git_work_tree(repo_path)
    logger.info(
        "cloning_into_new_directory" if not reused else "reusing_session_clone",
        https_repo_url=https_repo_url,
        parent_dir=parent_dir,
        repo_path=repo_path,
        depth_info=depth_info,
        branch_info=branch_info,
    )

    try:
        if not reused:
            clone_cmd = ["git", "clone"]
            if depth > 0:
                clone_cmd.extend(["--depth", str(depth)])
            if branch:
                clone_cmd.extend(["--branch", branch])
            clone_cmd.extend([https_repo_url, repo_path])

            output = _run_shell_command(
                clone_cmd,
                working_directory=parent_dir,
            )

            if _command_failed(output):
                error_msg = f"Failed to clone repository: {output}"
                logger.error("error", message=error_msg)
                _cleanup_clone_dest(
                    session_name, repo_path, ephemeral_parent=ephemeral_parent
                )
                raise Exception(error_msg)

            logger.info(
                "successfully_cloned_to",
                https_repo_url=https_repo_url,
                repo_path=repo_path,
            )

        _write_playwright_env_file(repo_path, session_name)

        return repo_path

    except Exception as e:
        logger.error(
            "failed_to_clone_repository",
            https_repo_url=https_repo_url,
            error=e,
            exc_info=True,
        )
        if not reused:
            _cleanup_clone_dest(
                session_name, repo_path, ephemeral_parent=ephemeral_parent
            )
        raise Exception(f"Failed to clone repository: {str(e)}") from e


def switch_branch(repo_path: str, branch: str) -> str:
    """Switch branches through the discovery agent's CI-aware command runner."""
    return _switch_branch_with_runner(
        repo_path,
        branch,
        command_runner=_run_shell_command,
    )


@require_access(level="write")
def create_branch(repo_path: str, branch: str, from_branch: str | None = None) -> str:
    """Create a new branch in a local repository.

    Args:
        repo_path: The local directory path of the Git repository.
        branch: The name of the new branch.
        from_branch: Branch to create from. When omitted, auto-detect the
            remote default (``main``/``master``/other) — do not assume ``master``.

    Returns:
        A confirmation message or an error string.

    """
    logger.debug("running_git_fetch_origin_in", repo_path=repo_path)
    fetch_output = _run_shell_command(
        ["git", "fetch", "origin"], working_directory=repo_path
    )
    if _command_failed(fetch_output):
        logger.error("git_fetch_failed", fetch_output=fetch_output)
        return f"Failed to fetch from origin: {fetch_output}"

    if from_branch is None or not str(from_branch).strip():
        from_branch = detect_default_branch(repo_path)
        logger.info("create_branch_using_detected_default", from_branch=from_branch)

    logger.info(
        "creating_branch_from_in_repo",
        branch=branch,
        from_branch=from_branch,
        repo_path=repo_path,
    )

    source_branch = (
        from_branch
        if from_branch.upper() == "HEAD" or "/" in from_branch
        else f"origin/{from_branch}"
    )

    command = ["git", "checkout", "-b", branch, source_branch]
    logger.debug("running_in", join=" ".join(command), repo_path=repo_path)
    output = _run_shell_command(command, working_directory=repo_path)

    if _command_failed(output) and "already exists" in output:
        logger.info("branch_already_exists_checking_out", branch=branch)
        output = _run_shell_command(
            ["git", "checkout", branch], working_directory=repo_path
        )

    if _command_failed(output):
        logger.error("git_checkout_failed", output=output)
        return output

    logger.info("branch_created_successfully_in", branch=branch, repo_path=repo_path)
    return f"Branch '{branch}' created locally."


@require_access(level="write")
def push_files(repo_path: str, branch: str, message: str) -> str:
    """Add all changes, commits them, and pushes to origin (the upstream repository), setting upstream tracking.

    Args:
        repo_path: The local directory path of the Git repository.
        branch: The branch to push to.
        message: The commit message.

    Returns:
        A confirmation message or an error string.

    """
    logger.info(
        "pushing_files_to_branch_in_with_message",
        branch=branch,
        repo_path=repo_path,
        message=message,
    )
    logger.debug("running_git_add_in", repo_path=repo_path)
    add_output = _run_shell_command(["git", "add", "."], working_directory=repo_path)
    if _command_failed(add_output):
        logger.error("git_add_failed", add_output=add_output)
        return f"Failed to add files: {add_output}"

    logger.debug("running_git_commit_m_in", message=message, repo_path=repo_path)
    commit_output = _run_shell_command(
        ["git", "commit", "-m", message], working_directory=repo_path
    )
    if _command_failed(commit_output):
        if "nothing to commit" not in commit_output:
            logger.error("git_commit_failed", commit_output=commit_output)
            return f"Failed to commit: {commit_output}"
        logger.info("git_commit_nothing_to_commit_proceeding_to_push")

    logger.debug(
        "running_git_push_set_upstream_origin_in", branch=branch, repo_path=repo_path
    )
    push_output = _run_shell_command(
        ["git", "push", "--set-upstream", "origin", branch], working_directory=repo_path
    )
    if _command_failed(push_output):
        logger.error("git_push_failed", push_output=push_output)
        return f"Failed to push: {push_output}"

    logger.info("successfully_pushed_changes_to", branch=branch)
    return f"Pushed changes to '{branch}'."


@require_access(level="write")
def apply_patch(repo_path: str, patch_file_path: str) -> str:
    """Apply a patch file to a local repository.

    Args:
        repo_path: The local directory path of the Git repository.
        patch_file_path: The file path to the .patch file.

    Returns:
        A confirmation message or an error string.

    """
    logger.info("applying_patch_to_repo", repo_path=repo_path)
    repo_real = os.path.realpath(repo_path)
    patch_real = os.path.realpath(patch_file_path)
    if not patch_real.startswith(repo_real + os.sep) and patch_real != repo_real:
        logger.error("patch_file_is_outside_the_repository_directory_rejected")
        return "Error: Patch file must reside within the repository directory."
    if not os.path.exists(patch_file_path):
        logger.error("patch_file_not_found")
        return "Error: Patch file not found."

    command = ["git", "apply", "--index", patch_file_path]
    logger.debug("running_in", join=" ".join(command), repo_path=repo_path)
    apply_output = _run_shell_command(command, working_directory=repo_path)

    if _command_failed(apply_output):
        if "patch does not apply" in apply_output:
            logger.error("patch_does_not_apply_cleanly", apply_output=apply_output)
            return f"Error: Patch does not apply cleanly. Details: {apply_output}"
        logger.error("git_apply_failed", apply_output=apply_output)
        return f"Failed to apply patch: {apply_output}"

    logger.info(
        "patch_applied_successfully_and_changes_staged", patch_file_path=patch_file_path
    )
    return "Patch applied successfully and changes staged."


def search_repositories(
    query: str,
    limit: int = 10,
    include_forks: str = "true",
    owner: Optional[str] = None,  # noqa: UP007
) -> str:
    """Search for repositories on GitHub.

    Args:
        query: The search query.
        limit: The maximum number of results to return.
        include_forks: Include forks in fetched repositories: 'false', 'true', or 'only'. Defaults to 'true'.
        owner: Filter repositories by owner (username or organization).

    Returns:
        A JSON string of the search results.

    """
    logger.info("searching_for_repositories_with_query", query=query)
    command = [
        "gh",
        "search",
        "repos",
        query,
        "--limit",
        str(limit),
        "--include-forks",
        include_forks,
        "--json",
        "fullName,description,url,isFork,owner,forksCount,stargazersCount",
    ]

    if owner:
        command.extend(["--owner", owner])
        logger.info("filtering_by_owner", owner=owner)

    output = _run_shell_command(command)
    if _command_failed(output):
        logger.error("gh_search_repos_failed", output=output)
        return f"Failed to search repositories: {output}"
    logger.info("successfully_searched_for_repositories")
    return output


@require_access(level="write")
def create_pull_request(
    repository: str, base: str, head: str, title: str, body: str
) -> str:
    """Create a pull request on GitHub.

    Args:
        repository: The repository to create the pull request in (e.g., 'owner/repo').
        base: The target/destination branch to merge INTO. Pass '' if unknown —
            '', 'main', and 'master' are all resolved to the repository's actual
            default branch via the GitHub API rather than assumed, since a repo's
            default branch is sometimes neither 'main' nor 'master'.
        head: The source branch to merge FROM (e.g., 'feature-branch').
        title: The title of the pull request.
        body: The body of the pull request.

    Returns:
        The URL of the created pull request or an error message.

    Example:
        create_pull_request('owner/repo', 'main', 'feature-branch', 'Add feature', 'Description')

    """
    # Get user email from authorization context if available
    # Use lazy import to avoid circular dependency
    user_email = None

    try:
        from slack_orchestrator.callbacks import get_user_email_from_context

        user_email = get_user_email_from_context()
        if user_email:
            logger.info("adding_user_attribution_to_pr")
        else:
            logger.debug("create_pull_request_user_email_not_available_in_context")
    except ImportError:
        logger.debug("create_pull_request_get_user_email_from_context_not_availabl")
    except Exception as e:
        logger.warning(
            "create_pull_request_error_getting_user_email_from_context", error=e
        )

    if user_email:
        body = append_pull_request_creator_attribution(body, user_email)
    else:
        logger.info("create_pull_request_no_user_email_available_pr_will_be_creat")

    # Validate inputs
    if not repository or "/" not in repository:
        error_msg = f"Invalid repository format: '{repository}'. Expected 'owner/repo'."
        logger.error("error", message=error_msg)
        return f"Failed to create pull request: {error_msg}"

    if not head:
        error_msg = "Head branch must be specified."
        logger.error("error", message=error_msg)
        return f"Failed to create pull request: {error_msg}"

    if not title:
        error_msg = "Pull request title cannot be empty."
        logger.error("error", message=error_msg)
        return f"Failed to create pull request: {error_msg}"

    owner, _, repo_name = repository.partition("/")
    if should_resolve_default_base(base):
        try:
            token = github_app_auth.installation_token(owner)
            base = get_repository_default_branch(token, owner, repo_name)
        except (
            github_app_auth.GitHubAppAuthError,
            httpx.HTTPError,
            KeyError,
            ValueError,
        ) as exc:
            logger.error(
                "github_default_branch_lookup_failed",
                repository=repository,
                error=str(exc),
            )
            return f"Failed to create pull request: could not resolve default branch: {exc}"

    same_branch_error = same_base_and_head_error(
        repository=repository, base=base, head=head
    )
    if same_branch_error:
        return same_branch_error

    logger.info(
        f"Creating pull request in '{repository}': "
        f"merging FROM '{head}' INTO '{base}' "
        f"with title '{title}'"
    )

    command = [
        "gh",
        "pr",
        "create",
        "--repo",
        repository,
        "--base",
        base,
        "--head",
        head,
        "--title",
        title,
        "--body",
        body or "No description provided.",  # Provide default if body is empty
    ]

    output = _run_shell_command(command)

    if _command_failed(output):
        logger.error("gh_pr_create_failed", output=output)
        # Provide more helpful error message
        error_hint = (
            "\n\nTroubleshooting tips:"
            f"\n- Verify base branch '{base}' exists in the repository '{repository}'"
            f"\n- Verify head branch '{head}' exists and has been pushed to '{repository}'"
            "\n- Ensure you have necessary permissions (may need to be a collaborator or use --maintainer-can-modify)"
            "\n- Check if a PR already exists between these branches"
        )
        return f"Failed to create pull request: {output}{error_hint}"

    logger.info("successfully_created_pull_request", output=output)
    return output


def _list_issues_via_search_api(
    owner: str,
    repo: str,
    *,
    state: str,
    limit: int,
    labels: list[str] | None,
    search: str,
    token: str,
) -> list[dict] | str:
    """Query GitHub Search API for issues. Returns issue dicts or an error string."""
    q_parts = [f"repo:{owner}/{repo}", "is:issue"]
    if state == "open":
        q_parts.append("is:open")
    elif state == "closed":
        q_parts.append("is:closed")
    for label in labels or []:
        label = label.strip()
        if not label:
            continue
        if " " in label or ":" in label:
            q_parts.append(f'label:"{label}"')
        else:
            q_parts.append(f"label:{label}")
    q_parts.append(search)
    query = " ".join(q_parts)
    response = httpx.get(
        f"{_github_api_base_url()}/search/issues",
        headers=_github_headers(token),
        params={
            "q": query,
            "per_page": min(100, limit),
            "page": 1,
        },
        timeout=30,
    )
    if response.status_code != 200:
        return f"Command failed: HTTP {response.status_code}: {response.text}"
    payload = response.json()
    if not isinstance(payload, dict):
        return "Command failed: unexpected Search API response"
    items = payload.get("items") or []
    if not isinstance(items, list):
        return "Command failed: unexpected Search API items"
    issues: list[dict] = []
    for issue in items:
        if not isinstance(issue, dict) or issue.get("pull_request"):
            continue
        issues.append(issue)
        if len(issues) >= limit:
            break
    return issues


def _list_issues_via_repo_list(
    owner: str,
    repo: str,
    *,
    state: str,
    limit: int,
    labels: list[str] | None,
    search: str | None,
    token: str,
) -> list[dict] | str:
    """Paginate ``/repos/.../issues`` with optional client-side substring filter."""
    issues: list[dict] = []
    page = 1
    needle = search.lower() if search else ""
    while len(issues) < limit:
        response = httpx.get(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/issues",
            headers=_github_headers(token),
            params={
                "state": state,
                "labels": ",".join(labels or []),
                "per_page": min(100, limit - len(issues)),
                "page": page,
            },
            timeout=30,
        )
        if response.status_code != 200:
            return f"Command failed: HTTP {response.status_code}: {response.text}"
        page_items = response.json()
        if not isinstance(page_items, list) or not page_items:
            break
        for issue in page_items:
            if not isinstance(issue, dict) or issue.get("pull_request"):
                continue
            if needle:
                haystack = f"{issue.get('title') or ''}\n{issue.get('body') or ''}"
                if needle not in haystack.lower():
                    continue
            issues.append(issue)
            if len(issues) >= limit:
                break
        page += 1
    return issues


def list_github_issues(
    owner: str,
    repo: str,
    state: str = "open",
    limit: int = 50,
    labels: list[str] | str | None = None,
    search: str | None = None,
) -> str:
    """List GitHub issues for a repository, optionally filtered by state, labels, or a search query.

    Use this tool **before** creating a new issue to check for duplicates.

    When ``search`` is set, prefers the GitHub Search API (tokenized title/body match
    within the repo). Falls back to paginated list + substring filter if Search fails.

    Args:
        owner: The owner (user or organization) of the repository.
        repo: The repository name.
        state: Filter by issue state: 'open', 'closed', or 'all'. Defaults to 'open'.
        limit: Maximum number of issues to return (1–200). Defaults to 50.
        labels: Filter issues that have ALL of the listed labels (optional).
        search: Free-text search string — matched against issue titles and bodies (optional).
                Searches only within the specified ``state`` filter. Whitespace is normalized.

    Returns:
        A JSON array of issue objects, each containing ``number``, ``title``, ``state``,
        ``state_reason`` (GitHub close reason: ``completed``, ``not_planned``, or null),
        ``labels``, ``assignees``, ``author``, ``createdAt``, ``updatedAt``, and ``url``.
        Returns an error message string on failure.

    Example:
        list_github_issues("my-org", "my-repo")
        list_github_issues("my-org", "my-repo", state="all", search="login button")
        list_github_issues("my-org", "my-repo", labels=["bug"], limit=20)

    """
    if not owner or not repo:
        error_msg = "Both 'owner' and 'repo' must be provided."
        logger.error("error", message=error_msg)
        return f"Failed to list issues: {error_msg}"

    valid_states = {"open", "closed", "all"}
    if state not in valid_states:
        error_msg = f"'state' must be one of {sorted(valid_states)}, got '{state}'."
        logger.error("error", message=error_msg)
        return f"Failed to list issues: {error_msg}"

    limit = max(1, min(limit, 200))
    labels = _coerce_str_list(labels)
    search_norm = _normalize_issue_search(search) if search else None

    repository = f"{owner}/{repo}"
    logger.info(
        f"Listing issues from '{repository}' (state={state}, limit={limit}, "
        f"labels={labels or []}, search={search_norm!r})"
    )

    try:
        token = github_app_auth.installation_token(owner)
        issues: list[dict] | str
        if search_norm:
            issues = _list_issues_via_search_api(
                owner,
                repo,
                state=state,
                limit=limit,
                labels=labels,
                search=search_norm,
                token=token,
            )
            if isinstance(issues, str):
                logger.warning(
                    "github_search_api_failed_falling_back_to_list",
                    error=issues[:200],
                    repository=repository,
                )
                issues = _list_issues_via_repo_list(
                    owner,
                    repo,
                    state=state,
                    limit=limit,
                    labels=labels,
                    search=search_norm,
                    token=token,
                )
        else:
            issues = _list_issues_via_repo_list(
                owner,
                repo,
                state=state,
                limit=limit,
                labels=labels,
                search=None,
                token=token,
            )
        if isinstance(issues, str):
            output = issues
        else:
            output = json.dumps([_github_issue_to_tool_json(issue) for issue in issues])
    except github_app_auth.GitHubAppAuthError as exc:
        output = f"Command failed: GitHub App authentication failed: {exc}"
    except httpx.HTTPError as exc:
        output = f"Command failed: GitHub API request failed: {exc}"
    except Exception as e:  # noqa: BLE001
        logger.error("error_running_github_issue_list", error=e)
        output = f"Command failed: {str(e)}"

    if _command_failed(output):
        logger.error("github_rest_issue_list_failed", output=output)
        return f"Failed to list issues from '{repository}': {output}"

    logger.info("successfully_listed_issues_from", repository=repository)
    return output


def fetch_github_issue(owner: str, repo: str, issue_number: int) -> str:
    """Fetch a GitHub issue by number and return its details as JSON.

    Args:
        owner: The owner (user or organization) of the repository.
        repo: The repository name.
        issue_number: The issue number to fetch (must be a positive integer).

    Returns:
        A JSON string containing issue fields (number, title, state, state_reason,
        body, labels, assignees, author, createdAt, updatedAt, url, comments) on
        success, or an error message. ``state_reason`` is GitHub's close reason
        (``completed``, ``not_planned``, or null when open).

    Example:
        fetch_github_issue("my-org", "my-repo", 42)

    """
    if not owner or not repo:
        error_msg = "Both 'owner' and 'repo' must be provided."
        logger.error("error", message=error_msg)
        return f"Failed to fetch issue: {error_msg}"

    if issue_number <= 0:
        error_msg = f"'issue_number' must be a positive integer, got {issue_number}."
        logger.error("error", message=error_msg)
        return f"Failed to fetch issue: {error_msg}"

    repository = f"{owner}/{repo}"
    logger.info("fetching_issue_from", issue_number=issue_number, repository=repository)

    try:
        token = github_app_auth.installation_token(owner)
        response = httpx.get(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/issues/{issue_number}",
            headers=_github_headers(token),
            timeout=30,
        )
        if response.status_code != 200:
            output = f"Command failed: HTTP {response.status_code}: {response.text}"
        else:
            issue = response.json()
            comments_response = httpx.get(
                f"{_github_api_base_url()}/repos/{owner}/{repo}/issues/{issue_number}/comments",
                headers=_github_headers(token),
                params={"per_page": 100},
                timeout=30,
            )
            if comments_response.status_code != 200:
                output = (
                    f"Command failed: HTTP {comments_response.status_code}: "
                    f"{comments_response.text}"
                )
            else:
                issue_json = _github_issue_to_tool_json(issue)
                issue_json["comments"] = _github_comments_to_tool_json(
                    comments_response.json()
                )
                output = json.dumps(issue_json)
    except github_app_auth.GitHubAppAuthError as exc:
        output = f"Command failed: GitHub App authentication failed: {exc}"
    except httpx.HTTPError as exc:
        output = f"Command failed: GitHub API request failed: {exc}"
    except Exception as e:  # noqa: BLE001
        logger.error("error_running_github_issue_view", error=e)
        output = f"Command failed: {str(e)}"

    if _command_failed(output):
        logger.error("github_rest_issue_view_failed", output=output)
        return f"Failed to fetch issue #{issue_number} from '{repository}': {output}"

    logger.info(
        "successfully_fetched_issue_from",
        issue_number=issue_number,
        repository=repository,
    )
    return output


_VALID_CLOSE_STATE_REASONS = {"completed", "not_planned"}


def comment_on_github_issue(owner: str, repo: str, issue_number: int, body: str) -> str:
    """Post a comment on a GitHub issue.

    Args:
        owner: The owner (user or organization) of the repository.
        repo: The repository name.
        issue_number: The issue number to comment on (must be a positive integer).
        body: Markdown body for the issue comment.

    Returns:
        JSON string with issue_number, comment_id, html_url, and repository on
        success, or an error message string on failure.

    Example:
        comment_on_github_issue("my-org", "my-repo", 42, "Slack source: https://...")

    """
    if not owner or not repo:
        error_msg = "Both 'owner' and 'repo' must be provided."
        logger.error("error", message=error_msg)
        return f"Failed to comment on issue: {error_msg}"

    if issue_number <= 0:
        error_msg = f"'issue_number' must be a positive integer, got {issue_number}."
        logger.error("error", message=error_msg)
        return f"Failed to comment on issue: {error_msg}"

    comment_body = body.strip()
    if not comment_body:
        error_msg = "'body' must be a non-empty string."
        logger.error("error", message=error_msg)
        return f"Failed to comment on issue: {error_msg}"

    repository = f"{owner}/{repo}"
    logger.info(
        "commenting_on_issue_in",
        issue_number=issue_number,
        repository=repository,
    )

    try:
        token = github_app_auth.installation_token(owner)
        response = httpx.post(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/issues/{issue_number}/comments",
            headers=_github_headers(token),
            json={"body": comment_body},
            timeout=30,
        )
        if response.status_code != 201:
            output = f"Command failed: HTTP {response.status_code}: {response.text}"
        else:
            data = response.json()
            output = json.dumps(
                {
                    "issue_number": issue_number,
                    "comment_id": data.get("id"),
                    "html_url": data.get("html_url"),
                    "repository": repository,
                }
            )
    except github_app_auth.GitHubAppAuthError as exc:
        output = f"Command failed: GitHub App authentication failed: {exc}"
    except httpx.HTTPError as exc:
        output = f"Command failed: GitHub API request failed: {exc}"
    except Exception as e:  # noqa: BLE001
        logger.error("error_running_github_issue_comment", error=e)
        output = f"Command failed: {str(e)}"

    if _command_failed(output):
        logger.error("github_rest_issue_comment_failed", output=output)
        return f"Failed to comment on issue #{issue_number} in '{repository}': {output}"

    logger.info(
        "successfully_commented_on_issue_in",
        issue_number=issue_number,
        repository=repository,
    )
    return output


def close_github_issue(
    owner: str,
    repo: str,
    issue_number: int,
    state_reason: str = "completed",
    comment: str | None = None,
) -> str:
    """Close a GitHub issue, optionally leaving a closing comment first.

    Args:
        owner: The owner (user or organization) of the repository.
        repo: The repository name.
        issue_number: The issue number to close (must be a positive integer).
        state_reason: "completed" (fixed/resolved/shipped) or "not_planned"
            (won't fix, duplicate, not a bug). Defaults to "completed".
        comment: Optional closing note posted as a comment before closing.
            Posting failure is non-fatal — the issue is still closed.

    Returns:
        JSON string with issue_number, html_url, repository, and state on
        success, or an error message string on failure.

    Example:
        close_github_issue("my-org", "my-repo", 42)
        close_github_issue("my-org", "my-repo", 42, state_reason="not_planned",
                            comment="Duplicate of #40.")

    """
    if not owner or not repo:
        error_msg = "Both 'owner' and 'repo' must be provided."
        logger.error("error", message=error_msg)
        return f"Failed to close issue: {error_msg}"

    if issue_number <= 0:
        error_msg = f"'issue_number' must be a positive integer, got {issue_number}."
        logger.error("error", message=error_msg)
        return f"Failed to close issue: {error_msg}"

    if state_reason not in _VALID_CLOSE_STATE_REASONS:
        error_msg = (
            f"'state_reason' must be one of {sorted(_VALID_CLOSE_STATE_REASONS)}, "
            f"got '{state_reason}'."
        )
        logger.error("error", message=error_msg)
        return f"Failed to close issue: {error_msg}"

    repository = f"{owner}/{repo}"
    logger.info(
        "closing_issue_in",
        issue_number=issue_number,
        repository=repository,
        state_reason=state_reason,
    )

    try:
        token = github_app_auth.installation_token(owner)

        if comment:
            comment_response = httpx.post(
                f"{_github_api_base_url()}/repos/{owner}/{repo}/issues/{issue_number}/comments",
                headers=_github_headers(token),
                json={"body": comment},
                timeout=30,
            )
            if comment_response.status_code != 201:
                logger.warning(
                    "github_close_issue_comment_failed",
                    issue_number=issue_number,
                    repository=repository,
                    status_code=comment_response.status_code,
                    body=comment_response.text,
                )

        response = httpx.patch(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/issues/{issue_number}",
            headers=_github_headers(token),
            json={"state": "closed", "state_reason": state_reason},
            timeout=30,
        )
        if response.status_code != 200:
            output = f"Command failed: HTTP {response.status_code}: {response.text}"
        else:
            data = response.json()
            output = json.dumps(
                {
                    "issue_number": data.get("number", issue_number),
                    "html_url": data.get("html_url"),
                    "repository": repository,
                    "state": data.get("state", "closed"),
                }
            )
    except github_app_auth.GitHubAppAuthError as exc:
        output = f"Command failed: GitHub App authentication failed: {exc}"
    except httpx.HTTPError as exc:
        output = f"Command failed: GitHub API request failed: {exc}"
    except Exception as e:  # noqa: BLE001
        logger.error("error_running_github_issue_close", error=e)
        output = f"Command failed: {str(e)}"

    if _command_failed(output):
        logger.error("github_rest_issue_close_failed", output=output)
        return f"Failed to close issue #{issue_number} in '{repository}': {output}"

    logger.info(
        "successfully_closed_issue_in",
        issue_number=issue_number,
        repository=repository,
    )
    return output


def _create_label(
    owner: str,
    repo: str,
    token: str,
    name: str,
    *,
    color: str | None,
    description: str | None,
) -> httpx.Response:
    """POST one label to the repo. 201 = created, 422 = already exists."""
    payload: dict[str, str] = {"name": name}
    if color:
        payload["color"] = color.lstrip("#")
    if description:
        payload["description"] = description
    return httpx.post(
        f"{_github_api_base_url()}/repos/{owner}/{repo}/labels",
        headers=_github_headers(token),
        json=payload,
        timeout=10,
    )


def _ensure_labels_exist(owner: str, repo: str, token: str, labels: list[str]) -> None:
    """Best-effort pre-create any of *labels* that don't already exist in *repo*.

    Per GitHub's own docs, labels that don't already exist in the repo are
    silently dropped from an issue-create payload unless the caller has
    push access — and GitHub App installation tokens (what we auth with)
    are known to hit this even with issues:write permission. Without this,
    our own deterministic ``priority:``/``domain:``/``product:``/``status:``
    labels (and ``bug``, on a repo that had it removed) would never actually
    land on a freshly-onboarded repo. Creating a label that already exists
    returns 422, which is treated as success; any other failure is logged
    and swallowed — a label pre-create hiccup should never block filing the
    issue itself.
    """
    for label in labels:
        try:
            response = _create_label(
                owner, repo, token, label, color=None, description=None
            )
        except httpx.HTTPError as exc:
            logger.warning("github_label_precreate_failed", label=label, error=str(exc))
            continue
        if response.status_code not in (201, 422):
            logger.warning(
                "github_label_precreate_failed",
                label=label,
                status_code=response.status_code,
                body=response.text,
            )


def list_github_labels(owner: str, repo: str) -> str:
    """List every label defined on a repository.

    Use this before inventing a new label (e.g. a ``product:<slug>`` label)
    to check whether an equivalent one already exists, so near-duplicate
    labels (``product:your-org-com`` vs ``product:your-org-com-alt``) don't pile up.

    Args:
        owner: The owner (user or organization) of the repository.
        repo: The repository name.

    Returns:
        JSON string with a list of ``{"name", "color", "description"}``
        objects on success, or an error message string on failure.

    Example:
        list_github_labels("my-org", "my-repo")

    """
    if not owner or not repo:
        error_msg = "Both 'owner' and 'repo' must be provided."
        logger.error("error", message=error_msg)
        return f"Failed to list labels: {error_msg}"

    repository = f"{owner}/{repo}"
    try:
        token = github_app_auth.installation_token(owner)
        response = httpx.get(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/labels",
            headers=_github_headers(token),
            params={"per_page": 100},
            timeout=30,
        )
    except github_app_auth.GitHubAppAuthError as exc:
        return f"Failed to list labels in '{repository}': GitHub App authentication failed: {exc}"
    except httpx.HTTPError as exc:
        return (
            f"Failed to list labels in '{repository}': GitHub API request failed: {exc}"
        )

    if response.status_code != 200:
        return f"Failed to list labels in '{repository}': HTTP {response.status_code}: {response.text}"

    labels = [
        {
            "name": label.get("name", ""),
            "color": label.get("color", ""),
            "description": label.get("description") or "",
        }
        for label in response.json()
    ]
    return json.dumps(labels)


def create_github_label(
    owner: str,
    repo: str,
    name: str,
    color: str | None = None,
    description: str | None = None,
) -> str:
    """Create a label on a repository if it doesn't already exist.

    Idempotent: if a label with this exact name already exists, that is
    treated as success rather than an error. Prefer calling
    ``list_github_labels`` first to check for an existing equivalent label
    before creating a new one.

    Args:
        owner: The owner (user or organization) of the repository.
        repo: The repository name.
        name: The label name (must be non-empty), e.g. "product:your-org.com".
        color: Optional 6-character hex color, without the leading '#'.
        description: Optional short description shown in the GitHub UI.

    Returns:
        JSON string with ``{"name", "created"}`` on success, or an error
        message string on failure.

    Example:
        create_github_label("my-org", "my-repo", "product:your-org.com")

    """
    if not owner or not repo:
        error_msg = "Both 'owner' and 'repo' must be provided."
        logger.error("error", message=error_msg)
        return f"Failed to create label: {error_msg}"

    if not name or not name.strip():
        error_msg = "'name' cannot be empty."
        logger.error("error", message=error_msg)
        return f"Failed to create label: {error_msg}"

    repository = f"{owner}/{repo}"
    try:
        token = github_app_auth.installation_token(owner)
        response = _create_label(
            owner, repo, token, name, color=color, description=description
        )
    except github_app_auth.GitHubAppAuthError as exc:
        return f"Failed to create label in '{repository}': GitHub App authentication failed: {exc}"
    except httpx.HTTPError as exc:
        return f"Failed to create label in '{repository}': GitHub API request failed: {exc}"

    if response.status_code == 201:
        return json.dumps({"name": name, "created": True})
    if response.status_code == 422:
        return json.dumps({"name": name, "created": False})
    return f"Failed to create label in '{repository}': HTTP {response.status_code}: {response.text}"


def create_github_issue(
    owner: str,
    repo: str,
    title: str,
    body: str = "",
    labels: list[str] | str | None = None,
    assignees: list[str] | str | None = None,
    screenshot_paths: list[str] | str | None = None,
) -> str:
    """Create a new GitHub issue in the specified repository.

    If ``screenshot_paths`` is provided, each file is uploaded to a dedicated
    ``screenshots`` branch in the target repository via the GitHub Contents API
    and the resulting image URLs are appended to the issue body as markdown
    images.  Upload failures are non-fatal — the issue is still created with a
    text note in place of any image that could not be uploaded.

    Args:
        owner: The owner (user or organization) of the repository.
        repo: The repository name.
        title: The issue title (must be non-empty).
        body: The issue body/description (optional).
        labels: Label names to apply (list or a single/comma-separated string).
        assignees: GitHub usernames to assign (list or a single/comma-separated
            string).
        screenshot_paths: Local file paths of screenshots to embed in the issue
            body.  Paths inside ``BROWSER_MEDIA_PATH``, under ``/tmp/``, or under
            session ``bug-search/.../audit/evidence/`` are accepted.

    Returns:
        JSON string with ``issue_number``, ``html_url``, and ``repository`` on success,
        or an error message string on failure.

    Example:
        create_github_issue("my-org", "my-repo", "Bug: login fails", "Steps to reproduce...")
        create_github_issue("my-org", "my-repo", "Feature request", labels=["enhancement"])
        create_github_issue(
            "my-org", "my-repo", "Bug: broken UI",
            screenshot_paths=["/tmp/browser-media/browser/shot.png"],
        )

    """
    if not owner or not repo:
        error_msg = "Both 'owner' and 'repo' must be provided."
        logger.error("error", message=error_msg)
        return f"Failed to create issue: {error_msg}"

    if not title or not title.strip():
        error_msg = "Issue 'title' cannot be empty."
        logger.error("error", message=error_msg)
        return f"Failed to create issue: {error_msg}"

    labels = _coerce_str_list(labels)
    assignees = _coerce_str_list(assignees)
    screenshot_paths = _coerce_str_list(screenshot_paths)

    # Upload screenshots and append their URLs to the body
    final_body = body or ""
    if screenshot_paths:
        screenshot_section_lines: list[str] = []
        for idx, path in enumerate(screenshot_paths, start=1):
            result = upload_screenshot_to_github(path, owner, repo)
            if result.startswith("Failed") or result.startswith("Error"):
                logger.warning(
                    f"Screenshot upload failed for '{path}': {result}. "
                    "Falling back to text reference."
                )
                screenshot_section_lines.append(
                    f"**Screenshot {idx}:** *(upload failed — file: `{path}`)*"
                )
            else:
                description = Path(path).stem.replace("_", " ").title()
                screenshot_section_lines.append(
                    f"**Screenshot {idx}:** {description}\n\n![{description}]({result})"
                )

        if screenshot_section_lines:
            screenshots_block = "\n\n---\n\n## Screenshots\n\n" + "\n\n".join(
                screenshot_section_lines
            )
            final_body = final_body + screenshots_block

    repository = f"{owner}/{repo}"
    logger.info("creating_issue_in", title=title, repository=repository)

    try:
        token = github_app_auth.installation_token(owner)
        payload: dict[str, object] = {
            "title": title,
            "body": final_body,
        }
        if labels:
            _ensure_labels_exist(owner, repo, token, labels)
            payload["labels"] = labels
        if assignees:
            payload["assignees"] = assignees

        response = httpx.post(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/issues",
            headers=_github_headers(token),
            json=payload,
            timeout=30,
        )
    except github_app_auth.GitHubAppAuthError as exc:
        output = f"Command failed: GitHub App authentication failed: {exc}"
    except httpx.HTTPError as exc:
        output = f"Command failed: GitHub API request failed: {exc}"
    except Exception as exc:  # noqa: BLE001
        logger.error("error_running_github_issue_create", error=exc)
        output = f"Command failed: {str(exc)}"
    else:
        if response.status_code != 201:
            output = f"Command failed: HTTP {response.status_code}: {response.text}"
        else:
            data = response.json()
            output = data.get("html_url") or data.get("url") or response.text

    if _command_failed(output):
        logger.error("github_rest_issue_create_failed", output=output)
        return f"Failed to create issue in '{repository}': {output}"

    logger.info(
        "successfully_created_issue_in", repository=repository, strip=output.strip()
    )
    return _format_issue_created_response(repository, output)


def assign_github_issue(
    owner: str,
    repo: str,
    issue_number: int,
    assignees: list[str] | str | None = None,
    labels: list[str] | str | None = None,
) -> str:
    """Add assignees and/or labels to an existing GitHub issue (additive).

    Use this when ``create_github_issue`` skipped assignment/labels, or to
    update an issue already on a board. Does not replace existing assignees
    or labels.

    Args:
        owner: The owner (user or organization) of the repository.
        repo: The repository name.
        issue_number: The issue number to update (must be a positive integer).
        assignees: GitHub usernames to add (list or a single/comma-separated
            string).
        labels: Label names to add (list or a single/comma-separated string).

    Returns:
        JSON string with ``issue_number``, ``html_url``, ``repository``,
        ``assignees``, and ``labels`` on success, or an error message.

    """
    if not owner or not repo:
        error_msg = "Both 'owner' and 'repo' must be provided."
        logger.error("error", message=error_msg)
        return f"Failed to assign issue: {error_msg}"

    if issue_number <= 0:
        error_msg = f"'issue_number' must be a positive integer, got {issue_number}."
        logger.error("error", message=error_msg)
        return f"Failed to assign issue: {error_msg}"

    assignees = _coerce_str_list(assignees)
    labels = _coerce_str_list(labels)
    if not assignees and not labels:
        error_msg = "Provide assignees and/or labels."
        logger.error("error", message=error_msg)
        return f"Failed to assign issue: {error_msg}"

    repository = f"{owner}/{repo}"
    logger.info(
        "assigning_issue_in",
        issue_number=issue_number,
        repository=repository,
        assignees=assignees,
        labels=labels,
    )

    try:
        token = github_app_auth.installation_token(owner)
        html_url: str | None = None
        if assignees:
            response = httpx.post(
                f"{_github_api_base_url()}/repos/{owner}/{repo}/issues/{issue_number}/assignees",
                headers=_github_headers(token),
                json={"assignees": assignees},
                timeout=30,
            )
            if response.status_code not in (200, 201):
                output = f"Command failed: HTTP {response.status_code}: {response.text}"
            else:
                data = response.json()
                html_url = data.get("html_url") if isinstance(data, dict) else None
                output = None
        else:
            output = None
        if output is None and labels:
            _ensure_labels_exist(owner, repo, token, labels)
            response = httpx.post(
                f"{_github_api_base_url()}/repos/{owner}/{repo}/issues/{issue_number}/labels",
                headers=_github_headers(token),
                json={"labels": labels},
                timeout=30,
            )
            if response.status_code not in (200, 201):
                output = f"Command failed: HTTP {response.status_code}: {response.text}"
            elif html_url is None:
                data = response.json()
                if isinstance(data, dict):
                    html_url = data.get("html_url")
        if output is None:
            output = json.dumps(
                {
                    "issue_number": issue_number,
                    "html_url": html_url
                    or f"https://github.com/{owner}/{repo}/issues/{issue_number}",
                    "repository": repository,
                    "assignees": assignees or [],
                    "labels": labels or [],
                }
            )
    except github_app_auth.GitHubAppAuthError as exc:
        output = f"Command failed: GitHub App authentication failed: {exc}"
    except httpx.HTTPError as exc:
        output = f"Command failed: GitHub API request failed: {exc}"
    except Exception as exc:  # noqa: BLE001
        logger.error("error_running_github_issue_assign", error=exc)
        output = f"Command failed: {str(exc)}"

    if _command_failed(output):
        logger.error("github_rest_issue_assign_failed", output=output)
        return f"Failed to assign issue #{issue_number} in '{repository}': {output}"

    logger.info(
        "successfully_assigned_issue_in",
        issue_number=issue_number,
        repository=repository,
    )
    return output


def _ensure_public_bucket(client: object, bucket: str) -> None:
    """Create *bucket* as a public Supabase Storage bucket if it does not exist.

    Silently succeeds when the bucket already exists. Any unexpected error is
    re-raised so the caller can surface it to the user.

    Args:
        client: An initialised Supabase client instance with a ``storage``
            attribute.
        bucket: Name of the Supabase Storage bucket to create if absent.

    Returns:
        None. Creates the bucket as a side-effect when it does not exist.

    """
    existing = {b.name for b in client.storage.list_buckets()}  # type: ignore[union-attr]
    if bucket not in existing:
        logger.info("supabase_storage_bucket_not_found_creating_it", bucket=bucket)
        client.storage.create_bucket(bucket, options={"public": True})  # type: ignore[union-attr]
        logger.info("bucket_created_successfully", bucket=bucket)


def upload_screenshot_to_github(  # noqa: PLR0911
    file_path: str,
    owner: str,
    repo: str,
) -> str:
    """Upload a local screenshot to Supabase Storage and return its public URL.

    The returned URL can be embedded directly in any GitHub issue, PR, or comment
    body using standard markdown image syntax::

        ![description](<returned_url>)

    Uses the already-configured ``CORE_AUTOMATION_SUPABASE_URL`` /
    ``CORE_AUTOMATION_SUPABASE_API_KEY`` Supabase instance.  Images are
    stored in the ``DISCOVERY_SCREENSHOTS_BUCKET`` bucket (default: ``screenshots``).
    The bucket is created automatically as a public bucket on first use if it does
    not already exist.

    For security, only files inside ``BROWSER_MEDIA_PATH``, under ``/tmp/``, or under
    the bound session workspace ``…/bug-search/…/audit/evidence/`` can be uploaded.

    Args:
        file_path: Absolute local path to the screenshot (PNG, JPEG, WebP, or GIF).
            Must be inside ``settings.BROWSER_MEDIA_PATH``, under ``/tmp/``, or under
            session ``bug-search/.../audit/evidence/``.
        owner: GitHub repository owner — kept for API compatibility; not used in
            the upload itself but may be used for path scoping in future.
        repo: GitHub repository name — same note as ``owner``.

    Returns:
        The public Supabase Storage URL on success, or an error string starting
        with ``"Failed"`` on failure.

    Example:
        url = upload_screenshot_to_github(
            "/tmp/browser-media/browser/shot.png",
            "my-org",
            "my-repo",
        )
        # url → "https://<project>.supabase.co/storage/v1/object/public/screenshots/..."

    """
    if not file_path:
        return "Failed: 'file_path' must be provided."

    resolved = _resolve_screenshot_local_path(file_path)
    if not _is_allowed_screenshot_path(resolved):
        return (
            f"Failed: '{file_path}' is outside the allowed directories "
            f"({settings.BROWSER_MEDIA_PATH}, /tmp/, or session "
            "bug-search/.../audit/evidence/). Only screenshots from those "
            "locations can be uploaded."
        )

    if resolved.is_dir():
        return f"Failed: Path is not a file: '{file_path}'"

    # Screenshots land on either volume: browser/Android/TestMu captures and Slack
    # image dumps are written on this container, while savePath captures and
    # bug-search evidence live on the code-executor volume this container never
    # mounts. Both sit under /tmp, so the path alone cannot say which. Prefer the
    # local file and fall back to the executor, rather than enumerating writers.
    local_file = resolved.is_file()
    on_executor = (
        not local_file and executor_session_for_path(str(resolved)) is not None
    )
    if not local_file and not on_executor:
        return f"Failed: File not found: '{file_path}'"

    supabase_url = settings.CORE_AUTOMATION_SUPABASE_URL
    supabase_key = settings.CORE_AUTOMATION_SUPABASE_API_KEY
    if not supabase_url or not supabase_key:
        return "Failed: CORE_AUTOMATION_SUPABASE_URL and CORE_AUTOMATION_SUPABASE_API_KEY must be set to upload screenshots."

    try:
        image_bytes = (
            resolved.read_bytes()
            if local_file
            else run_sync(read_file_bytes(str(resolved)))
        )
    except Exception as e:  # noqa: BLE001
        logger.error("failed_to_read_screenshot_file", file_path=file_path, error=e)
        return f"Failed to read screenshot file: {e}"

    content_type = mimetypes.guess_type(str(resolved))[0] or "image/png"
    suffix = resolved.suffix.lower() or ".png"
    timestamp = int(time.time() * 1000)
    unique_id = str(uuid.uuid4())[:8]
    remote_path = f"screenshot_{timestamp}_{unique_id}{suffix}"

    bucket = settings.DISCOVERY_SCREENSHOTS_BUCKET

    logger.info(
        f"Uploading '{resolved.name}' ({len(image_bytes)} bytes) to "
        f"Supabase Storage bucket '{bucket}' as '{remote_path}'"
    )

    try:
        client = create_client(supabase_url, supabase_key)
        _ensure_public_bucket(client, bucket)
        client.storage.from_(bucket).upload(
            path=remote_path,
            file=image_bytes,
            file_options={"content-type": content_type},
        )
        public_url: str = client.storage.from_(bucket).get_public_url(remote_path)
    except Exception as e:  # noqa: BLE001
        logger.error("supabase_storage_upload_failed_for", file_path=file_path, error=e)
        return f"Failed to upload screenshot to Supabase Storage: {e}"

    logger.info("screenshot_uploaded_successfully", public_url=public_url)
    return public_url
