"""Shared GitHub review tools with pluggable access policy."""

import os
import uuid
from collections.abc import Callable
from types import SimpleNamespace

import httpx

from src.config.settings import settings
from src.logging import get_logger
from src.tools.command_line_allowed_paths import command_failed as _command_failed
from src.tools.command_line_strict import run_command_blocking as run_command
from src.tools.executor_client import call_executor_file_op
from src.utils import github_app_auth
from src.utils.github import normalize_repo_slug, to_https_repo_url
from src.utils.session_workspace import current_session_name, current_session_workspace

logger = get_logger(__name__)

AccessValidator = Callable[[str], str | None]


def _clone_repo_url(repository: str) -> str:
    """HTTPS clone/fetch URL for the code-executor."""
    return to_https_repo_url(repository)


def _rmtree(session_name: str, path: str) -> dict:
    """Remove a directory via the code-executor."""
    return call_executor_file_op("rmtree", {"session_name": session_name, "path": path})


def _new_session_temp_dir(prefix: str) -> tuple[str, str] | None:
    """Create a fresh directory under the bound session's workspace.

    mkdir goes through the executor service.

    Returns ``(session_name, temp_dir)``, or ``None`` if no session workspace
    is bound.
    """
    session_name = current_session_name()
    ws_root = current_session_workspace()
    if session_name is None or ws_root is None:
        return None

    temp_dir = os.path.join(ws_root, f"{prefix}{uuid.uuid4().hex[:8]}")
    result = call_executor_file_op(
        "mkdir", {"session_name": session_name, "path": temp_dir}
    )
    if "error" in result:
        logger.error("executor_mkdir_failed", temp_dir=temp_dir, error=result["error"])
        return None
    return session_name, temp_dir


def _git_clone_command(
    repository: str,
    destination: str,
    *,
    depth: int = 1,
    branch: str | None = None,
) -> list[str]:
    command = ["git", "clone"]
    if depth > 0:
        command.extend(["--depth", str(depth)])
    if branch:
        command.extend(["--branch", branch, "--single-branch"])
    command.extend([_clone_repo_url(repository), destination])
    return command


def create_code_reviewer_access_validator() -> AccessValidator:
    """Create an organization-based access validator for code review.

    Uses the same comma-separated allowlist as other GitHub tooling
    (`ALLOWED_GITHUB_ORGS`) so org policy is configured in one place.
    """

    def validate(repository: str) -> str | None:
        normalized_repo = normalize_repo_slug(repository)
        owner = normalized_repo.split("/", 1)[0] if "/" in normalized_repo else ""
        allowed_orgs = [
            org.strip()
            for org in settings.ALLOWED_GITHUB_ORGS.split(",")
            if org.strip()
        ]
        if owner in allowed_orgs:
            return None
        return (
            f"Repository '{normalized_repo}' (owner: {owner}) is not from an allowed organization. "
            f"Code Reviewer agent can only access repositories from: {allowed_orgs}"
        )

    return validate


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": settings.GITHUB_API_VERSION,
    }


def _self_authored_pr(repository: str, pr_number: int) -> bool:
    """True when the App token authored this PR.

    GitHub forbids APPROVE and REQUEST_CHANGES on a self-authored PR.
    """
    slug = normalize_repo_slug(repository)
    if "/" not in slug:
        return False
    owner, repo = slug.split("/", 1)
    try:
        token = github_app_auth.installation_token(owner)
    except github_app_auth.GitHubAppAuthError:
        return False
    api = settings.GITHUB_API_BASE_URL.rstrip("/")
    headers = _github_headers(token)
    try:
        pr_resp = httpx.get(
            f"{api}/repos/{owner}/{repo}/pulls/{pr_number}",
            headers=headers,
            timeout=30,
        )
        pr_resp.raise_for_status()
        author = str((pr_resp.json().get("user") or {}).get("login") or "").strip()
        gql = httpx.post(
            f"{api}/graphql",
            headers=headers,
            json={"query": "{ viewer { login } }"},
            timeout=30,
        )
        gql.raise_for_status()
        payload = gql.json()
        if payload.get("errors"):
            return False
        viewer = str(
            ((payload.get("data") or {}).get("viewer") or {}).get("login") or ""
        ).strip()
    except (httpx.HTTPError, ValueError, TypeError):
        logger.warning(
            "could_not_compare_pr_author_to_token_identity",
            repository=slug,
            pr_number=pr_number,
        )
        return False
    return bool(author and viewer) and author.casefold() == viewer.casefold()


_SELF_REVIEW_EVENTS = frozenset({"approve", "request-changes"})


def _is_self_review_rejection(output: str) -> bool:
    return "own pull request" in output.lower()


def create_review_github_tools(
    validate_repository_access: AccessValidator,
) -> SimpleNamespace:
    """Create the shared GitHub review toolset."""

    def clone_repository(
        repo_url: str,
        branch: str | None = None,
        depth: int = 1,
    ) -> str:
        """Clone a single repository/branch as-is.

        `branch` must exist in `repo_url` itself. For reviewing a pull
        request, do NOT guess the branch's org/owner from the PR's
        `headRefName` (it may live in a fork under a different org than the
        base repository) — call `clone_repository` with no `branch` (or the
        base repo's default branch) and then use `checkout_pull_request`,
        which resolves the PR's head commit directly from the base
        repository via GitHub's `pull/<number>/head` ref and therefore works
        regardless of which org/fork the source branch actually lives in.
        """
        logger.info(
            "cloning_repository_branch_depth",
            repo_url=repo_url,
            branch=branch,
            depth=depth,
        )

        access_error = validate_repository_access(repo_url)
        if access_error:
            logger.error("github_access_error", message=str(access_error))
            return f"Access denied: {access_error}"

        session_temp_dir = _new_session_temp_dir("pr_review_")
        if session_temp_dir is None:
            error_msg = (
                "No session workspace is bound for this request. Bind a "
                "session workspace before calling clone_repository."
            )
            logger.error("error", message=error_msg)
            return f"Failed to clone repository: {error_msg}"
        session_name, temp_dir = session_temp_dir
        logger.debug("created_session_temporary_directory", temp_dir=temp_dir)

        repo_name = normalize_repo_slug(repo_url).rsplit("/", maxsplit=1)[-1]
        repo_path = os.path.join(temp_dir, repo_name)
        command = _git_clone_command(
            repo_url,
            repo_path,
            depth=depth,
            branch=branch,
        )
        output = run_command(command, working_directory=temp_dir)
        if _command_failed(output):
            logger.error("git_repo_clone_failed", output=output)
            _rmtree(session_name, temp_dir)
            return f"Failed to clone repository: {output}"

        logger.info("successfully_cloned_repository_to", repo_path=repo_path)
        return repo_path

    def checkout_pull_request(repository: str, pr_number: int) -> str:
        """Clone `repository` (the PR's base repo) and check out the PR's head commit.

        `repository` should be the base repo (target org), e.g.
        "your-org/conductor" — the same value passed to
        `get_pull_request_info`. This works correctly even when the PR's
        source branch lives in a fork under a different org: the PR head is
        fetched via GitHub's `pull/<pr_number>/head` ref against the base
        repo, so no org/owner lookup for the source branch is needed. This
        is the preferred way to access a PR's actual code — prefer it over
        `clone_repository` with an explicit branch name.
        """
        logger.info(
            "checking_out_pr_from_repository",
            pr_number=pr_number,
            repository=repository,
        )
        access_error = validate_repository_access(repository)
        if access_error:
            logger.error("github_access_error", message=str(access_error))
            return f"Access denied: {access_error}"

        session_temp_dir = _new_session_temp_dir(f"pr_{pr_number}_")
        if session_temp_dir is None:
            error_msg = (
                "No session workspace is bound for this request. Bind a "
                "session workspace before calling checkout_pull_request."
            )
            logger.error("error", message=error_msg)
            return f"Failed to checkout pull request: {error_msg}"
        session_name, temp_dir = session_temp_dir
        logger.debug("created_session_temporary_directory", temp_dir=temp_dir)

        normalized_repo = normalize_repo_slug(repository)
        repo_name = normalized_repo.rsplit("/", maxsplit=1)[-1]
        repo_path = os.path.join(temp_dir, repo_name)
        clone_command = _git_clone_command(repository, repo_path, depth=1)
        clone_output = run_command(clone_command, working_directory=temp_dir)
        if _command_failed(clone_output):
            logger.error("git_repo_clone_failed", clone_output=clone_output)
            _rmtree(session_name, temp_dir)
            return f"Failed to clone repository: {clone_output}"

        local_branch = f"pr-{pr_number}"
        fetch_repo_url = _clone_repo_url(repository)
        fetch_output = run_command(
            [
                "git",
                "fetch",
                "--depth",
                "1",
                fetch_repo_url,
                f"pull/{pr_number}/head:{local_branch}",
            ],
            working_directory=repo_path,
        )
        if _command_failed(fetch_output):
            logger.error("git_pr_fetch_failed", fetch_output=fetch_output)
            _rmtree(session_name, temp_dir)
            return f"Failed to fetch PR: {fetch_output}"

        checkout_output = run_command(
            ["git", "checkout", local_branch],
            working_directory=repo_path,
        )
        if _command_failed(checkout_output):
            logger.error("git_pr_checkout_failed", checkout_output=checkout_output)
            _rmtree(session_name, temp_dir)
            return f"Failed to checkout PR: {checkout_output}"

        logger.info(
            "successfully_checked_out_pr_at",
            pr_number=pr_number,
            repo_path=repo_path,
        )
        return repo_path

    def cleanup_repository(repo_path: str) -> str:
        logger.info("cleaning_up_repository_at", repo_path=repo_path)
        session_name = current_session_name()
        ws_root = current_session_workspace()
        if session_name is None or ws_root is None:
            error_msg = "No session workspace is bound for this request."
            logger.error("error", message=error_msg)
            return f"Failed to clean up repository: {error_msg}"

        if not (repo_path == ws_root or repo_path.startswith(ws_root + "/")):
            error_msg = f"Safety check failed: Will not delete directory outside the session workspace: {repo_path}"
            logger.error("error", message=error_msg)
            return error_msg
        if not any(
            keyword in repo_path for keyword in ["pr_review_", "pr_", "github_tools_"]
        ):
            error_msg = f"Safety check failed: Will not delete non-temporary directory: {repo_path}"
            logger.error("error", message=error_msg)
            return error_msg

        result = _rmtree(session_name, repo_path)
        if "error" in result:
            logger.error("cleanup_rmtree_failed", error=result["error"])
            return f"Failed to clean up repository: {result['error']}"
        logger.info("successfully_cleaned_up", repo_path=repo_path)
        return f"Successfully cleaned up repository at: {repo_path}"

    def get_pull_request_info(repository: str, pr_number: int) -> str:
        logger.info(
            "getting_information_for_pr_in", pr_number=pr_number, repository=repository
        )
        access_error = validate_repository_access(repository)
        if access_error:
            logger.error("github_access_error", message=str(access_error))
            return f"Access denied: {access_error}"
        output = run_command(
            [
                "gh",
                "pr",
                "view",
                str(pr_number),
                "--repo",
                repository,
                "--json",
                "number,title,body,state,author,baseRefName,headRefName,headRepository,headRepositoryOwner,files,commits,additions,deletions,changedFiles,url",
            ]
        )
        if _command_failed(output):
            logger.error("gh_pr_view_failed", output=output)
            return f"Failed to get pull request information: {output}"
        logger.info("successfully_retrieved_information_for_pr", pr_number=pr_number)
        return output

    def get_pull_request_diff(
        repository: str,
        pr_number: int,
        file_path: str | None = None,
    ) -> str:
        logger.info(
            "getting_diff_for_pr_in", pr_number=pr_number, repository=repository
        )
        access_error = validate_repository_access(repository)
        if access_error:
            logger.error("github_access_error", message=str(access_error))
            return f"Access denied: {access_error}"

        output = run_command(
            ["gh", "pr", "diff", str(pr_number), "--repo", repository, "--patch"]
        )
        if _command_failed(output):
            logger.error("gh_pr_diff_failed", output=output)
            return f"Failed to get pull request diff: {output}"

        if file_path and output:
            lines = output.split("\n")
            file_diff_lines: list[str] = []
            in_target_file = False
            for line in lines:
                if line.startswith("diff --git"):
                    if file_path in line:
                        in_target_file = True
                        file_diff_lines.append(line)
                    else:
                        in_target_file = False
                elif in_target_file:
                    file_diff_lines.append(line)
            if file_diff_lines:
                filtered_output = "\n".join(file_diff_lines)
                logger.info("filtered_diff_for_file", file_path=file_path)
                return filtered_output
            logger.warning("file_not_found_in_pr_diff", file_path=file_path)
            return f"File '{file_path}' not found in pull request changes."

        logger.info("successfully_retrieved_diff_for_pr", pr_number=pr_number)
        return output

    def get_pull_request_files(repository: str, pr_number: int) -> str:
        logger.info(
            "getting_changed_files_for_pr_in",
            pr_number=pr_number,
            repository=repository,
        )
        access_error = validate_repository_access(repository)
        if access_error:
            logger.error("github_access_error", message=str(access_error))
            return f"Access denied: {access_error}"
        output = run_command(
            [
                "gh",
                "pr",
                "view",
                str(pr_number),
                "--repo",
                repository,
                "--json",
                "files",
            ]
        )
        if _command_failed(output):
            logger.error("gh_pr_view_failed", output=output)
            return f"Failed to get pull request files: {output}"
        logger.info("successfully_retrieved_files_list_for_pr", pr_number=pr_number)
        return output

    def add_pull_request_comment(
        repository: str,
        pr_number: int,
        comment_body: str,
    ) -> str:
        access_error = validate_repository_access(repository)
        if access_error:
            logger.error("github_access_error", message=str(access_error))
            return f"Access denied: {access_error}"
        if not comment_body or not comment_body.strip():
            error_msg = "Comment body cannot be empty."
            logger.error("error", message=error_msg)
            return f"Failed to add comment: {error_msg}"

        output = run_command(
            [
                "gh",
                "pr",
                "comment",
                str(pr_number),
                "--repo",
                repository,
                "--body",
                comment_body,
            ]
        )
        if _command_failed(output):
            logger.error("gh_pr_comment_failed", output=output)
            return f"Failed to add comment to pull request: {output}"
        logger.info("successfully_added_comment_to_pr", pr_number=pr_number)
        return f"Comment added successfully to PR #{pr_number}"

    def review_pull_request(
        repository: str,
        pr_number: int,
        review_body: str,
        review_action: str = "comment",
    ) -> str:
        access_error = validate_repository_access(repository)
        if access_error:
            logger.error("github_access_error", message=str(access_error))
            return f"Access denied: {access_error}"

        valid_actions = ["comment", "approve", "request-changes"]
        # Normalize case/spacing defensively: LLM tool callers occasionally
        # emit "APPROVE" or "Request-Changes" instead of the exact enum value.
        review_action = review_action.strip().lower()
        if review_action not in valid_actions:
            error_msg = f"Invalid review action '{review_action}'. Must be one of: {valid_actions}"
            logger.error("error", message=error_msg)
            return f"Failed to submit review: {error_msg}"
        if not review_body or not review_body.strip():
            error_msg = "Review body cannot be empty."
            logger.error("error", message=error_msg)
            return f"Failed to submit review: {error_msg}"

        posted_action = review_action
        approve_disabled = (
            review_action == "approve" and not settings.REVIEWER_ALLOW_APPROVE
        )
        if approve_disabled:
            # The bot must not satisfy branch-protection approvals on its own.
            logger.info(
                "demoting_approve_to_comment_approve_disabled",
                repository=repository,
                pr_number=pr_number,
            )
            posted_action = "comment"
        elif review_action in _SELF_REVIEW_EVENTS and _self_authored_pr(
            repository, pr_number
        ):
            logger.info(
                "demoting_self_review_to_comment",
                repository=repository,
                pr_number=pr_number,
                requested_action=review_action,
            )
            posted_action = "comment"

        def _review_argv(action: str) -> list[str]:
            argv = [
                "gh",
                "pr",
                "review",
                str(pr_number),
                "--repo",
                repository,
                "--body",
                review_body,
            ]
            if action == "approve":
                argv.append("--approve")
            elif action == "request-changes":
                argv.append("--request-changes")
            else:
                argv.append("--comment")
            return argv

        output = run_command(_review_argv(posted_action))
        if (
            _command_failed(output)
            and posted_action in _SELF_REVIEW_EVENTS
            and _is_self_review_rejection(output)
        ):
            logger.warning(
                "github_rejected_self_review_retrying_as_comment",
                repository=repository,
                pr_number=pr_number,
                requested_action=posted_action,
            )
            posted_action = "comment"
            output = run_command(_review_argv(posted_action))
        if _command_failed(output):
            logger.error("gh_pr_review_failed", output=output)
            return f"Failed to submit review: {output}"
        logger.info(
            "successfully_submitted_review_to_pr",
            review_action=posted_action,
            pr_number=pr_number,
        )
        result = (
            f"Review submitted successfully to PR #{pr_number} "
            f"with action: {posted_action}"
        )
        if approve_disabled:
            result += (
                " (approve is disabled on this deployment, so the review was "
                "posted as a comment; a person must approve the PR)"
            )
        return result

    def get_pull_request_reviews(repository: str, pr_number: int) -> str:
        """Fetch all PR reviews (including the AI code reviewer's feedback)."""
        logger.info(
            "getting_reviews_for_pr_in", pr_number=pr_number, repository=repository
        )
        access_error = validate_repository_access(repository)
        if access_error:
            logger.error("github_access_error", message=str(access_error))
            return f"Access denied: {access_error}"
        output = run_command(
            [
                "gh",
                "pr",
                "view",
                str(pr_number),
                "--repo",
                repository,
                "--json",
                "reviews",
            ]
        )
        if _command_failed(output):
            logger.error("gh_pr_view_reviews_failed", output=output)
            return f"Failed to get pull request reviews: {output}"
        logger.info("successfully_retrieved_reviews_for_pr", pr_number=pr_number)
        return output

    def get_pull_request_comments(repository: str, pr_number: int) -> str:
        logger.info(
            "getting_comments_for_pr_in", pr_number=pr_number, repository=repository
        )
        access_error = validate_repository_access(repository)
        if access_error:
            logger.error("github_access_error", message=str(access_error))
            return f"Access denied: {access_error}"
        output = run_command(
            [
                "gh",
                "pr",
                "view",
                str(pr_number),
                "--repo",
                repository,
                "--json",
                "comments",
            ]
        )
        if _command_failed(output):
            logger.error("gh_pr_view_comments_failed", output=output)
            return f"Failed to get pull request comments: {output}"
        logger.info("successfully_retrieved_comments_for_pr", pr_number=pr_number)
        return output

    return SimpleNamespace(
        clone_repository=clone_repository,
        checkout_pull_request=checkout_pull_request,
        cleanup_repository=cleanup_repository,
        get_pull_request_info=get_pull_request_info,
        get_pull_request_diff=get_pull_request_diff,
        get_pull_request_files=get_pull_request_files,
        add_pull_request_comment=add_pull_request_comment,
        review_pull_request=review_pull_request,
        get_pull_request_comments=get_pull_request_comments,
        get_pull_request_reviews=get_pull_request_reviews,
    )
