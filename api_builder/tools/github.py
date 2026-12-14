"""GitHub tools for the api builder agent."""

import os
import shutil
import tempfile
from typing import Optional

from src.logging import get_logger
from src.tools.command_line_allowed_paths import command_failed as _command_failed
from src.tools.command_line_tmp_only import run_command_blocking as run_command
from src.tools.github_write_allowed_paths import _switch_branch_with_runner
from src.utils.github import to_https_repo_url, validate_github_organization

logger = get_logger(__name__)


def switch_branch(repo_path: str, branch: str) -> str:
    """Switch branches through the API builder's temporary-path command runner."""
    return _switch_branch_with_runner(
        repo_path,
        branch,
        command_runner=run_command,
    )


def clone_repository(repo_url: str) -> str:
    """Clone the upstream repository directly (no fork).

    Args:
        repo_url: HTTPS repository URL (e.g. ``https://github.com/org/repo.git``).
            SSH URLs and ``owner/repo`` shorthand are normalized to HTTPS.

    Returns:
        The full path to the cloned repository directory.

    Raises:
        Exception: If the clone operation fails or organization validation fails.

    """
    https_repo_url = to_https_repo_url(repo_url)

    # Validate GitHub organization before cloning
    if not validate_github_organization(https_repo_url):
        error_msg = (
            f"Repository organization validation failed for '{https_repo_url}'. "
            "Only repositories from allowed organizations can be cloned."
        )
        logger.error("error", message=error_msg)
        raise Exception(error_msg)

    temp_dir = tempfile.mkdtemp(prefix="github_tools_")
    logger.info(
        "cloning_into_new_directory", https_repo_url=https_repo_url, temp_dir=temp_dir
    )

    try:
        clone_output = run_command(
            ["git", "clone", https_repo_url], working_directory=temp_dir
        )
        if _command_failed(clone_output):
            raise Exception(f"git clone failed: {clone_output}")  # noqa: TRY301
        repo_name = os.listdir(temp_dir)[0]
        repo_path = os.path.join(temp_dir, repo_name)
        logger.info(
            "successfully_cloned_to", https_repo_url=https_repo_url, repo_path=repo_path
        )
        return repo_path

    except Exception as e:
        logger.error(
            "failed_to_clone_repository",
            https_repo_url=https_repo_url,
            error=e,
            exc_info=True,
        )
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise Exception(f"Failed to clone repository: {str(e)}") from e


def create_branch(repo_path: str, branch: str, from_branch: str = "master") -> str:
    """Create a new branch in a local repository.

    Args:
        repo_path: The local directory path of the Git repository.
        branch: The name of the new branch.
        from_branch: The branch to create from.

    Returns:
        A confirmation message or an error string.

    """
    logger.info(
        "creating_branch_from_in_repo",
        branch=branch,
        from_branch=from_branch,
        repo_path=repo_path,
    )
    logger.debug("running_git_fetch_origin_in", repo_path=repo_path)
    fetch_output = run_command(["git", "fetch", "origin"], working_directory=repo_path)
    if _command_failed(fetch_output):
        logger.error("git_fetch_failed", fetch_output=fetch_output)
        return f"Failed to fetch from origin: {fetch_output}"

    source_branch = f"origin/{from_branch}"
    if "/" in from_branch:
        source_branch = from_branch

    command = ["git", "checkout", "-b", branch, source_branch]
    logger.debug("running_in", join=" ".join(command), repo_path=repo_path)
    output = run_command(command, working_directory=repo_path)

    if _command_failed(output):
        logger.error("git_checkout_failed", output=output)
        return output

    logger.info("branch_created_successfully_in", branch=branch, repo_path=repo_path)
    return f"Branch '{branch}' created locally."


def push_files(repo_path: str, branch: str, message: str) -> str:
    """Stage all changes, commit, and push to origin (the upstream repository).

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

    # Git identity is set system-wide via /etc/gitconfig (configured at Docker build time).
    # No runtime "git config" call is needed.

    logger.debug("running_git_add_in", repo_path=repo_path)
    add_output = run_command(["git", "add", "."], working_directory=repo_path)
    if _command_failed(add_output):
        logger.error("git_add_failed", add_output=add_output)
        return f"Failed to add files: {add_output}"

    logger.debug("running_git_commit_m_in", message=message, repo_path=repo_path)
    commit_output = run_command(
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
    push_output = run_command(
        ["git", "push", "--set-upstream", "origin", branch], working_directory=repo_path
    )
    if _command_failed(push_output):
        logger.error("git_push_failed", push_output=push_output)
        return f"Failed to push: {push_output}"

    logger.info("successfully_pushed_changes_to", branch=branch)
    return f"Pushed changes to '{branch}'."


def apply_patch(repo_path: str, patch_file_path: str) -> str:
    """Apply a patch file to a local repository.

    Args:
        repo_path: The local directory path of the Git repository.
        patch_file_path: The file path to the .patch file.

    Returns:
        A confirmation message or an error string.

    """
    logger.info(
        "applying_patch_to_repo", patch_file_path=patch_file_path, repo_path=repo_path
    )
    if not os.path.exists(patch_file_path):
        logger.error("patch_file_not_found_at", patch_file_path=patch_file_path)
        return f"Error: Patch file not found at {patch_file_path}"

    command = ["git", "apply", "--index", patch_file_path]
    logger.debug("running_in", join=" ".join(command), repo_path=repo_path)
    apply_output = run_command(command, working_directory=repo_path)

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

    output = run_command(command)
    if _command_failed(output):
        logger.error("gh_search_repos_failed", output=output)
        return f"Failed to search repositories: {output}"
    logger.info("successfully_searched_for_repositories")
    return output


def create_pull_request(
    repository: str, base: str, head: str, title: str, body: str
) -> str:
    """Create a pull request on GitHub.

    Args:
        repository: The repository to create the pull request in (e.g., 'owner/repo').
        base: The target/destination branch to merge INTO (e.g., 'main', 'master', 'develop').
        head: The source branch to merge FROM (e.g., 'feature-branch').
        title: The title of the pull request.
        body: The body of the pull request.

    Returns:
        The URL of the created pull request or an error message.

    Example:
        create_pull_request('owner/repo', 'main', 'feature-branch', 'Add feature', 'Description')

    """
    # Validate inputs
    if not repository or "/" not in repository:
        error_msg = f"Invalid repository format: '{repository}'. Expected 'owner/repo'."
        logger.error("error", message=error_msg)
        return f"Failed to create pull request: {error_msg}"

    if not base or not head:
        error_msg = f"Base ('{base}') and head ('{head}') branches must be specified."
        logger.error("error", message=error_msg)
        return f"Failed to create pull request: {error_msg}"

    if not title:
        error_msg = "Pull request title cannot be empty."
        logger.error("error", message=error_msg)
        return f"Failed to create pull request: {error_msg}"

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

    output = run_command(command)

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


# Re-exported (not reimplemented): this is the canonical, GitHub-App/REST-based
# implementation with Slack-user attribution. github_write_bundle() resolves it
# by name off this module, so it must be importable here rather than duplicated
# with a thinner `gh pr edit` wrapper that would lose attribution/validation.
from src.tools.github_write_allowed_paths import (  # noqa: E402, F401
    update_pull_request_description,
)
