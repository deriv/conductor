"""Shared GitHub tools for allowed-path write agents."""

import os
import re
import shutil
import tempfile
from collections.abc import Callable

import httpx

from src.config.settings import settings
from src.logging import get_logger
from src.tools.authz import require_access
from src.tools.command_line_allowed_paths import command_failed as _command_failed
from src.tools.command_line_allowed_paths import run_command_blocking as run_command
from src.utils import github_app_auth
from src.utils.github import (
    append_pull_request_creator_attribution,
    to_https_repo_url,
    validate_github_organization,
)
from src.utils.session_workspace import current_session_workspace

logger = get_logger(__name__)

# Find full path to npm executable to satisfy bandit B607
_NPM_EXECUTABLE: str = shutil.which("npm") or "npm"


def _github_api_base_url() -> str:
    return settings.GITHUB_API_BASE_URL.rstrip("/")


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": settings.GITHUB_API_VERSION,
    }


_COMMON_UNSPECIFIED_BASE_BRANCHES = frozenset({"main", "master"})


def should_resolve_default_base(base: str) -> bool:
    """True when *base* was omitted or is a common placeholder, not a user target."""
    normalized = (base or "").strip().lower()
    return not normalized or normalized in _COMMON_UNSPECIFIED_BASE_BRANCHES


def resolve_pull_request_base(
    base: str,
    *,
    token: str,
    owner: str,
    repo: str,
) -> str:
    """Resolve *base* to the repository's real default branch when unspecified.

    Callers pass ``""``, ``"main"``, or ``"master"`` as a guess; this looks up
    the repository's actual ``default_branch`` via the GitHub API rather than
    assuming ``main``/``master``, since either can be wrong for a given repo.
    Any other explicit branch name is returned unchanged.
    """
    if not should_resolve_default_base(base):
        return base.strip()
    detected_base = get_repository_default_branch(token, owner, repo)
    requested = (base or "").strip()
    if requested and requested.lower() != detected_base.lower():
        logger.info(
            "create_pull_request_using_repo_default_branch",
            repository=f"{owner}/{repo}",
            requested_base=requested,
            default_branch=detected_base,
        )
    return detected_base


def get_repository_default_branch(token: str, owner: str, repo: str) -> str:
    response = httpx.get(
        f"{_github_api_base_url()}/repos/{owner}/{repo}",
        headers=_github_headers(token),
        timeout=30,
    )
    response.raise_for_status()
    default_branch = str(response.json()["default_branch"]).strip()
    if not default_branch:
        raise ValueError("GitHub repository default_branch is empty")
    return default_branch


def _normalize_branch_ref(ref: str) -> str:
    """Normalize a branch ref for equality checks (strip + drop refs/heads/)."""
    normalized = (ref or "").strip()
    if normalized.startswith("refs/heads/"):
        normalized = normalized[len("refs/heads/") :]
    return normalized


def _branch_names_equal(left: str, right: str) -> bool:
    left_norm = _normalize_branch_ref(left)
    right_norm = _normalize_branch_ref(right)
    if not left_norm or not right_norm:
        return False
    # Strip owner: prefix for cross-fork refs (owner:branch). GitHub branch
    # names are case-sensitive, so compare the bare branch portion exactly.
    left_branch = left_norm.split(":", 1)[-1]
    right_branch = right_norm.split(":", 1)[-1]
    return left_branch == right_branch


def same_base_and_head_error(*, repository: str, base: str, head: str) -> str | None:
    """Return a recovery-oriented error when base and head resolve to the same branch.

    Common on brand-new repos where the feature branch *is* the default branch
    (e.g. default_branch=openspec/add-foo). Creating a PR with head==base always
    422s with "No commits between X and X". Catch it before the API call so the
    agent gets actionable next steps instead of retrying the same payload.
    """
    if not _branch_names_equal(base, head):
        return None

    logger.error(
        "create_pull_request_base_equals_head",
        repository=repository,
        base=base,
        head=head,
    )
    return (
        f"Failed to create pull request: base and head resolve to the same branch "
        f"'{base}' in '{repository}'. GitHub rejects PRs with no commits between "
        "identical refs (HTTP 422: No commits between X and X).\n\n"
        "This usually means the repository's default branch is already your feature "
        "branch (common on newly created repos), or work was committed directly on "
        "the default branch.\n\n"
        "Recovery steps:\n"
        f"1. From the local clone, create a distinct delivery branch from '{base}' "
        f"(e.g. '{base}-delivery' or a short feature name).\n"
        "2. Ensure your commits are on that delivery branch "
        "(`git log base..head` must be non-empty).\n"
        "3. Push the delivery branch, then call create_pull_request again with:\n"
        f"   - base='{base}' (the repo default / integration branch)\n"
        "   - head=<the new delivery branch>\n"
        "4. Do not retry with the same base and head values."
    )


def _create_pull_request_failure_tips(
    *,
    repository: str,
    base: str,
    head: str,
    message: str,
) -> str:
    """Build troubleshooting tips for a failed GitHub PR create response."""
    tips = [
        f"\n- Verify base branch '{base}' exists in the repository '{repository}'",
        f"\n- Verify head branch '{head}' exists and has been pushed to '{repository}'",
        "\n- Check if a PR already exists between these branches",
    ]
    # base==head is rejected before the API call by same_base_and_head_error;
    # here we only enrich tips when GitHub reports identical histories under
    # distinct branch names (or the classic "No commits between X and Y" 422).
    lowered = (message or "").lower()
    if "no commits between" in lowered:
        tips.append(
            f"\n- base and head may point at the same commit history. Create a "
            f"distinct delivery branch from '{base}', push commits there, and open "
            f"the PR with head=<delivery branch> and base='{base}'."
        )
    return "".join(tips)


def _try_ls_remote_default_branch(repo_path: str, remote_name: str) -> str | None:
    """Return a remote's default branch from ``ls-remote --symref``, or ``None``."""
    output = run_command(
        ["git", "ls-remote", "--symref", remote_name, "HEAD"],
        working_directory=repo_path,
        expect_failure=True,
    )
    if _command_failed(output):
        return None
    for line in output.splitlines():
        if "ref: refs/heads/" in line:
            branch = line.split("refs/heads/")[1].split()[0]
            if branch:
                return branch
    return None


def _ensure_origin_head(repo_path: str, default_branch: str) -> None:
    """Best-effort: point ``refs/remotes/origin/HEAD`` at the known default branch.

    Shallow / single-branch clones (``git clone --depth 1 --branch <feature>``)
    leave ``origin/HEAD`` unset and do not fetch ``origin/<default>``, so
    ``git symbolic-ref --short refs/remotes/origin/HEAD`` and
    ``git remote set-head origin <default>`` both fail later when the agent
    (or :func:`detect_default_branch`) probes them. Fetch the tracking ref if
    it is missing, then set the symbolic head once so later probes work
    offline.
    """
    branch = (default_branch or "").strip()
    if not branch:
        return
    tracking_ref = f"refs/remotes/origin/{branch}"
    existing = run_command(
        ["git", "rev-parse", "--verify", tracking_ref],
        working_directory=repo_path,
        expect_failure=True,
    )
    if _command_failed(existing):
        fetch_output = run_command(
            ["git", "fetch", "origin", f"+refs/heads/{branch}:{tracking_ref}"],
            working_directory=repo_path,
        )
        if _command_failed(fetch_output):
            logger.warning(
                "failed_to_fetch_origin_head_branch",
                repo_path=repo_path,
                default_branch=branch,
                output=fetch_output[:200],
            )
            return
    output = run_command(
        ["git", "remote", "set-head", "origin", branch],
        working_directory=repo_path,
    )
    if _command_failed(output):
        logger.warning(
            "failed_to_set_origin_head",
            repo_path=repo_path,
            default_branch=branch,
            output=output[:200],
        )
        return
    logger.info(
        "set_origin_head_to_default_branch",
        repo_path=repo_path,
        default_branch=branch,
    )


_CLONE_LISTING_MAX_FILES = 200
_CLONE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def owner_repo_from_https_url(https_repo_url: str) -> tuple[str, str]:
    """Return ``(owner, repo)`` from a validated GitHub HTTPS URL."""
    parts = https_repo_url.rstrip("/").removesuffix(".git").split("/")
    owner = parts[-2] if len(parts) >= 2 else "owner"
    repo = parts[-1] or "repo"
    if not _CLONE_NAME_RE.fullmatch(owner):
        owner = "owner"
    if not _CLONE_NAME_RE.fullmatch(repo):
        repo = "repo"
    return owner, repo


def session_clone_paths(https_repo_url: str) -> tuple[str, str] | None:
    """Stable ``(parent_dir, repo_path)`` under the bound session, or None."""
    ws_root = current_session_workspace()
    if not ws_root:
        return None
    owner, repo = owner_repo_from_https_url(https_repo_url)
    parent = os.path.join(ws_root, "clones", owner)
    return parent, os.path.join(parent, repo)


def _is_git_work_tree(repo_path: str) -> bool:
    output = run_command(
        ["git", "rev-parse", "--is-inside-work-tree"],
        working_directory=repo_path,
        expect_failure=True,
    )
    return not _command_failed(output) and output.strip().lower() == "true"


def _list_repo_files(repo_path: str) -> str:
    """Return a compact ``git ls-files`` listing of the freshly cloned repo.

    The clone result is the only grounding the agent gets about the repo
    layout; without it, the model guesses conventional paths (e.g. Next.js
    ``src/app/not-found.tsx``) that may not exist. Best-effort: any failure
    yields an empty string so cloning never breaks over the listing.
    """
    output = run_command(["git", "ls-files"], working_directory=repo_path)
    if _command_failed(output):
        return ""
    files = sorted(line.strip() for line in output.splitlines() if line.strip())
    if not files:
        return ""
    shown = files[:_CLONE_LISTING_MAX_FILES]
    lines = [f"files ({len(files)} total):"]
    lines.extend(shown)
    if len(files) > len(shown):
        lines.append(
            f"... and {len(files) - len(shown)} more "
            "(run git ls-files or list the directory to see all)"
        )
    return "\n".join(lines)


def detect_default_branch(repo_path: str) -> str:
    """Detect a repository's default branch without assuming ``master``/``main``.

    Resolution order (first hit wins):
    1. ``origin/HEAD`` symbolic ref via ``git symbolic-ref`` (works offline once
       the clone recorded the remote head).
    2. ``git remote show origin`` "HEAD branch" line.
    3. ``git ls-remote --symref origin HEAD`` via :func:`_try_ls_remote_default_branch`.
    4. Local ``HEAD`` (the branch the clone currently sits on).

    Returns the detected branch name. Only when every probe fails does it fall
    back to ``"main"`` so callers always receive a usable value.
    """
    symref = run_command(
        ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        working_directory=repo_path,
        expect_failure=True,
    )
    if not _command_failed(symref):
        branch = symref.strip().removeprefix("origin/").strip()
        if branch:
            logger.info("detected_default_branch_via_symbolic_ref", branch=branch)
            return branch

    remote_show = run_command(
        ["git", "remote", "show", "origin"],
        working_directory=repo_path,
        expect_failure=True,
    )
    if not _command_failed(remote_show):
        for line in remote_show.splitlines():
            stripped = line.strip()
            if stripped.startswith("HEAD branch:"):
                branch = stripped.split(":", 1)[1].strip()
                if branch and branch != "(unknown)":
                    logger.info(
                        "detected_default_branch_via_remote_show", branch=branch
                    )
                    return branch

    branch = _try_ls_remote_default_branch(repo_path, "origin")
    if branch:
        logger.info("detected_default_branch_via_ls_remote", branch=branch)
        return branch

    current = run_command(
        ["git", "branch", "--show-current"], working_directory=repo_path
    )
    if not _command_failed(current) and current.strip():
        branch = current.strip()
        logger.info("detected_default_branch_via_local_head", branch=branch)
        return branch

    logger.warning("could_not_detect_default_branch_falling_back_to_main")
    return "main"


def create_clone_repository(
    *,
    auto_npm_install: bool = False,
) -> Callable[..., str]:
    """Create a clone tool with optional post-clone npm install."""

    def clone_repository(
        repo_url: str, depth: int = 1, branch: str | None = None
    ) -> str:
        """Clone a repository and return the path plus default-branch metadata."""
        https_repo_url = to_https_repo_url(repo_url)

        if not validate_github_organization(https_repo_url):
            error_msg = (
                f"Repository organization validation failed for '{https_repo_url}'. "
                "Only repositories from allowed organizations can be cloned."
            )
            logger.error("error", message=error_msg)
            raise Exception(error_msg)

        stable = session_clone_paths(https_repo_url)
        ephemeral_parent = False
        if stable:
            temp_dir, repo_path = stable
        else:
            temp_dir = tempfile.mkdtemp(prefix="github_tools_")
            repo_name = owner_repo_from_https_url(https_repo_url)[1]
            repo_path = os.path.join(temp_dir, repo_name)
            ephemeral_parent = True

        reused = _is_git_work_tree(repo_path)
        depth_info = f" (depth={depth})" if depth > 0 else " (full clone)"
        branch_info = f" (branch={branch})" if branch else ""
        logger.info(
            "cloning_into_new_directory" if not reused else "reusing_session_clone",
            clone_url=https_repo_url,
            temp_dir=temp_dir,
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
                output = run_command(clone_cmd, working_directory=temp_dir)
                if _command_failed(output):
                    raise Exception(f"Failed to clone repository: {output}")
                logger.info(
                    "successfully_cloned_to",
                    clone_url=https_repo_url,
                    repo_path=repo_path,
                )

            current = run_command(
                ["git", "branch", "--show-current"],
                working_directory=repo_path,
                expect_failure=True,
            )
            if branch or _command_failed(current) or not current.strip():
                default_branch = detect_default_branch(repo_path)
                if not reused:
                    _ensure_origin_head(repo_path, default_branch)
            else:
                default_branch = current.strip()

            files_listing = _list_repo_files(repo_path)

            if auto_npm_install and not reused:
                logger.info("running_npm_install_in_repo", repo_path=repo_path)
                npm_out = run_command(["npm", "install"], working_directory=repo_path)
                if _command_failed(npm_out):
                    logger.warning("npm_install_failed", output_text=npm_out)
                else:
                    logger.info("npm_install_completed_successfully")

            result = f"{repo_path}\ndefault_branch: {default_branch}"
            if files_listing:
                result += f"\n{files_listing}"
            return result
        except Exception as exc:
            logger.error(
                f"Failed to clone repository '{https_repo_url}': {exc}",
                exc_info=True,
            )
            if ephemeral_parent:
                shutil.rmtree(temp_dir, ignore_errors=True)
            raise Exception(f"Failed to clone repository: {str(exc)}") from exc

    clone_repository.__name__ = "clone_repository"
    return clone_repository


clone_repository = create_clone_repository()
clone_repository_with_npm_install = create_clone_repository(auto_npm_install=True)


def _fetch_mapping_covers_branch(
    mapping: str,
    remote_ref: str,
    tracking_ref: str,
) -> bool:
    """Return whether a positive fetch refspec maps the requested branch."""
    mapping = mapping.removeprefix("+")
    source, separator, destination = mapping.partition(":")
    if not separator or source.startswith("^"):
        return False

    if "*" not in source:
        return source == remote_ref and destination == tracking_ref
    if source.count("*") != 1 or destination.count("*") != 1:
        return False

    source_prefix, source_suffix = source.split("*", maxsplit=1)
    if not remote_ref.startswith(source_prefix) or not remote_ref.endswith(
        source_suffix
    ):
        return False

    capture_end = len(remote_ref) - len(source_suffix) if source_suffix else None
    wildcard = remote_ref[len(source_prefix) : capture_end]
    return destination.replace("*", wildcard) == tracking_ref


def _switch_branch_with_runner(
    repo_path: str,
    branch: str,
    *,
    command_runner: Callable[..., str],
) -> str:
    """Switch branches using the command sandbox selected by the calling agent."""
    logger.info("switching_to_branch_in_repo", branch=branch, repo_path=repo_path)

    local_branches = command_runner(
        ["git", "branch", "--list", branch], working_directory=repo_path
    )
    if _command_failed(local_branches):
        logger.error(
            "git_local_branch_check_failed",
            branch=branch,
            output=local_branches,
        )
        return f"Failed to switch to branch '{branch}': {local_branches}"

    if local_branches.strip():
        output = command_runner(
            ["git", "checkout", branch], working_directory=repo_path
        )
        if _command_failed(output):
            logger.error(
                "git_checkout_local_branch_failed", branch=branch, output=output
            )
            return f"Failed to switch to branch '{branch}': {output}"

        logger.info("switched_to_branch_in", branch=branch, repo_path=repo_path)
        return f"Switched to branch '{branch}'."

    remote_ref = f"refs/heads/{branch}"
    tracking_ref = f"refs/remotes/origin/{branch}"
    fetch_output = command_runner(
        ["git", "fetch", "origin", f"+{remote_ref}:{tracking_ref}"],
        working_directory=repo_path,
    )
    if _command_failed(fetch_output):
        logger.error(
            "git_fetch_branch_failed", branch=branch, fetch_output=fetch_output
        )
        return f"Failed to switch to branch '{branch}': fetch failed — {fetch_output}"

    fetch_mappings_output = command_runner(
        ["git", "config", "--get-all", "remote.origin.fetch"],
        working_directory=repo_path,
    )
    if _command_failed(fetch_mappings_output):
        logger.error(
            "git_remote_fetch_config_read_failed",
            branch=branch,
            output=fetch_mappings_output,
        )
        return f"Failed to switch to branch '{branch}': {fetch_mappings_output}"

    fetch_mappings = fetch_mappings_output.splitlines()
    if not any(
        _fetch_mapping_covers_branch(mapping, remote_ref, tracking_ref)
        for mapping in fetch_mappings
    ):
        remote_config_output = command_runner(
            ["git", "remote", "set-branches", "--add", "origin", "*"],
            working_directory=repo_path,
        )
        if _command_failed(remote_config_output):
            logger.error(
                "git_remote_branch_config_failed",
                branch=branch,
                output=remote_config_output,
            )
            return f"Failed to switch to branch '{branch}': {remote_config_output}"

    track_output = command_runner(
        ["git", "checkout", "--track", f"origin/{branch}"],
        working_directory=repo_path,
    )
    if _command_failed(track_output):
        logger.error(
            "git_checkout_track_origin_failed", branch=branch, track_output=track_output
        )
        return (
            f"Failed to switch to branch '{branch}'. "
            "Ensure the branch exists on origin or use create_branch to create it. "
            f"Details: {track_output}"
        )

    logger.info(
        "switched_to_remote_tracking_branch_in", branch=branch, repo_path=repo_path
    )
    return f"Switched to branch '{branch}' (tracked from origin/{branch})."


def switch_branch(repo_path: str, branch: str) -> str:
    """Switch to an existing local or remote branch in a repository.

    Remote branches are fetched by exact ref so this also works in shallow,
    single-branch clones without fetching every branch from ``origin``.
    """
    return _switch_branch_with_runner(
        repo_path,
        branch,
        command_runner=run_command,
    )


def checkout_commit(repo_path: str, ref: str) -> str:
    """Checkout a commit, branch, or tag inside an existing local clone.

    Auto-unshallows the repo if it was cloned with ``--depth`` so historical
    commits are reachable. Accepts any valid git reference:

    - commit SHA (e.g. ``"a1b2c3d"``)
    - branch name (e.g. ``"main"``)
    - tag (e.g. ``"v1.0.0"``)

    Args:
        repo_path: Local directory path of an existing Git repository.
        ref: Git reference to check out (commit SHA, branch, or tag).

    Returns:
        A confirmation message on success, or an error string starting with
        ``"Failed"``.

    """
    if not repo_path or not os.path.isdir(repo_path):
        error_msg = f"Failed to checkout: repo_path does not exist: {repo_path}"
        logger.error("error", message=error_msg)
        return error_msg
    if not ref or not ref.strip():
        error_msg = (
            "Failed to checkout: 'ref' must be a non-empty commit SHA, branch, or tag."
        )
        logger.error("error", message=error_msg)
        return error_msg

    ref = ref.strip()
    logger.info("checking_out_in", ref=ref, repo_path=repo_path)

    branch = ref
    for prefix in ("refs/heads/", "refs/remotes/origin/", "origin/"):
        if branch.startswith(prefix):
            branch = branch.removeprefix(prefix)
            break

    local_branches = run_command(
        ["git", "branch", "--list", branch], working_directory=repo_path
    )
    if not _command_failed(local_branches) and local_branches.strip():
        return _switch_branch_with_runner(
            repo_path,
            branch,
            command_runner=run_command,
        )

    remote_branch = run_command(
        ["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"],
        working_directory=repo_path,
    )
    if not _command_failed(remote_branch) and remote_branch.strip():
        return _switch_branch_with_runner(
            repo_path,
            branch,
            command_runner=run_command,
        )

    is_shallow = run_command(
        ["git", "rev-parse", "--is-shallow-repository"], working_directory=repo_path
    )
    if "true" in is_shallow.lower():
        logger.info(
            "repository_at_is_shallow_fetching_full_history", repo_path=repo_path
        )
        unshallow_output = run_command(
            ["git", "fetch", "--unshallow"], working_directory=repo_path
        )
        if _command_failed(unshallow_output):
            logger.warning(
                f"git fetch --unshallow in {repo_path} returned: {unshallow_output}. "
                "Proceeding with checkout anyway."
            )

    output = run_command(["git", "checkout", ref], working_directory=repo_path)
    if _command_failed(output):
        logger.error("git_checkout_failed", ref=ref, output=output)
        return f"Failed to checkout '{ref}': {output}"

    logger.info("successfully_checked_out_in", ref=ref, repo_path=repo_path)
    return f"Checked out '{ref}' in {repo_path}."


@require_access(level="write")
def create_branch(repo_path: str, branch: str, from_branch: str | None = None) -> str:
    """Create a new branch on the upstream clone (``origin``).

    When ``from_branch`` is omitted (or ``None``), the repository's default
    branch is auto-detected from the clone (``master``/``main``/anything else)
    instead of assuming a hardcoded name.
    """
    fetch_output = run_command(["git", "fetch", "origin"], working_directory=repo_path)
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

    output = run_command(
        ["git", "checkout", "-b", branch, source_branch], working_directory=repo_path
    )
    if _command_failed(output) and "already exists" in output:
        logger.info("branch_already_exists_checking_out", branch=branch)
        output = run_command(["git", "checkout", branch], working_directory=repo_path)
    if _command_failed(output):
        logger.error("git_checkout_failed", output=output)
        return output

    logger.info("branch_created_successfully_in", branch=branch, repo_path=repo_path)
    return f"Branch '{branch}' created locally."


@require_access(level="write")
def push_files(repo_path: str, branch: str, message: str) -> str:
    """Add all changes, commit them, and push to the remote branch."""
    logger.info(
        "pushing_files_to_branch_in_with_message",
        branch=branch,
        repo_path=repo_path,
        message=message,
    )
    current_branch_output = run_command(
        ["git", "branch", "--show-current"], working_directory=repo_path
    )
    current_branch = current_branch_output.strip()
    if not _command_failed(current_branch_output) and current_branch != branch:
        branch_exists = run_command(
            ["git", "rev-parse", "--verify", branch], working_directory=repo_path
        )
        checkout_cmd = ["git", "checkout", branch]
        if _command_failed(branch_exists):
            checkout_cmd = ["git", "checkout", "-b", branch]
        checkout_output = run_command(checkout_cmd, working_directory=repo_path)
        if _command_failed(checkout_output):
            logger.error(
                "git_checkout_branch_before_push_failed", output=checkout_output
            )
            return (
                f"Failed to checkout branch '{branch}' before push: {checkout_output}"
            )

    add_output = run_command(["git", "add", "."], working_directory=repo_path)
    if _command_failed(add_output):
        logger.error("git_add_failed", add_output=add_output)
        return f"Failed to add files: {add_output}"

    status_output = run_command(
        ["git", "status", "--porcelain"], working_directory=repo_path
    )
    if _command_failed(status_output):
        logger.error("git_status_failed", status_output=status_output)
        return f"Failed to inspect staged changes: {status_output}"

    if status_output.strip():
        commit_output = run_command(
            ["git", "commit", "-m", message], working_directory=repo_path
        )
        if _command_failed(commit_output):
            if "nothing to commit" not in commit_output:
                logger.error("git_commit_failed", commit_output=commit_output)
                return f"Failed to commit: {commit_output}"
            logger.info("git_commit_nothing_to_commit_proceeding_to_push")
    else:
        logger.info("git_status_clean_proceeding_to_push")
        default_branch = detect_default_branch(repo_path)
        ahead_count = run_command(
            ["git", "rev-list", f"{default_branch}..HEAD", "--count"],
            working_directory=repo_path,
        )
        if not _command_failed(ahead_count) and ahead_count.strip() == "0":
            logger.warning(
                "push_files_nothing_to_push",
                branch=branch,
                default_branch=default_branch,
            )
            return (
                f"Nothing to push: '{branch}' has no commits ahead of "
                f"'{default_branch}' and the working tree is clean. "
                "No changes were pushed."
            )

    push_output = run_command(
        ["git", "push", "--set-upstream", "origin", branch], working_directory=repo_path
    )
    if _command_failed(push_output):
        logger.error("git_push_failed", push_output=push_output)
        return f"Failed to push: {push_output}"

    logger.info("successfully_pushed_changes_to", branch=branch)
    return f"Pushed changes to '{branch}'."


@require_access(level="write")
def apply_patch(repo_path: str, patch_file_path: str) -> str:
    """Apply a patch file to a local repository."""
    logger.info(
        "applying_patch_to_repo", patch_file_path=patch_file_path, repo_path=repo_path
    )
    if not os.path.exists(patch_file_path):
        logger.error("patch_file_not_found_at", patch_file_path=patch_file_path)
        return f"Error: Patch file not found at {patch_file_path}"

    apply_output = run_command(
        ["git", "apply", "--index", patch_file_path], working_directory=repo_path
    )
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
    owner: str | None = None,
) -> str:
    """Search for repositories on GitHub."""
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


def _as_draft_flag(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


@require_access(level="write")
def create_pull_request(
    repository: str,
    base: str = "",
    head: str = "",
    title: str = "",
    body: str = "",
    draft: bool = False,
) -> str:
    """Create a same-repo pull request via REST using a GitHub App token.

    Pass ``draft=True`` for spec-only feature PRs so GitHub disables merge
    until Spec-to-PR archives the change and marks the PR ready.
    """
    user_email = None
    try:
        from slack_orchestrator.callbacks import get_user_email_from_context

        user_email = get_user_email_from_context()
        if user_email:
            logger.info("adding_user_attribution_to_pr", user_email=user_email)
        else:
            logger.debug("create_pull_request_user_email_not_available_in_context")
    except ImportError:
        logger.debug("create_pull_request_get_user_email_from_context_not_availabl")
    except Exception as exc:
        logger.warning(
            "create_pull_request_error_getting_user_email_from_context", error=exc
        )

    if user_email:
        body = append_pull_request_creator_attribution(body, user_email)
    else:
        logger.info("create_pull_request_no_user_email_available_pr_will_be_creat")

    if not repository or "/" not in repository:
        error_msg = f"Invalid repository format: '{repository}'. Expected 'owner/repo'."
        logger.error("error", message=error_msg)
        return f"Failed to create pull request: {error_msg}"
    if not head:
        error_msg = f"Head branch ('{head}') must be specified."
        logger.error("error", message=error_msg)
        return f"Failed to create pull request: {error_msg}"
    if not title:
        error_msg = "Pull request title cannot be empty."
        logger.error("error", message=error_msg)
        return f"Failed to create pull request: {error_msg}"

    owner, repo = repository.split("/", 1)
    try:
        token = github_app_auth.installation_token(owner)
    except github_app_auth.GitHubAppAuthError as exc:
        logger.error(
            "github_app_pr_token_mint_failed",
            repository=repository,
            error=str(exc),
        )
        return f"Failed to create pull request: {exc}"

    try:
        base = resolve_pull_request_base(base, token=token, owner=owner, repo=repo)
    except (httpx.HTTPError, KeyError, ValueError) as exc:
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
        "creating_pull_request_via_github_app_rest_api",
        repository=repository,
        head=head,
        base=base,
        title=title,
        draft=_as_draft_flag(draft),
    )

    try:
        response = httpx.post(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/pulls",
            headers=_github_headers(token),
            json={
                "title": title,
                "head": head,
                "base": base,
                "body": body or "No description provided.",
                "draft": _as_draft_flag(draft),
            },
            timeout=30,
        )
    except httpx.HTTPError as exc:
        logger.error(
            "github_rest_create_pr_request_failed",
            repository=repository,
            error=str(exc),
        )
        return f"Failed to create pull request: GitHub API request failed: {exc}"

    if response.status_code == 201:
        pr = response.json()
        number = pr.get("number")
        html_url = pr.get("html_url", "")
        logger.info(
            "successfully_created_pull_request_via_rest_api",
            repository=repository,
            number=number,
            url=html_url,
        )
        if number is None:
            return f"Pull request created successfully: {html_url}".strip()
        return f"Pull request created successfully #{number}: {html_url}".strip()

    try:
        error_payload = response.json()
    except ValueError:
        error_payload = {"message": response.text}
    message = error_payload.get("message") or response.text or "unknown error"
    errors = error_payload.get("errors")
    if errors:
        message = f"{message}: {errors}"
    logger.error(
        "github_rest_create_pr_failed",
        repository=repository,
        status_code=response.status_code,
        message=message,
    )
    tips = _create_pull_request_failure_tips(
        repository=repository, base=base, head=head, message=message
    )
    return (
        "Failed to create pull request: GitHub API returned HTTP "
        f"{response.status_code}: {message}\n\n"
        f"Troubleshooting tips:{tips}"
    )


@require_access(level="write")
def update_pull_request_description(
    repository: str,
    pr_number: int,
    body: str,
) -> str:
    """Update an existing pull request description via REST using a GitHub App token."""
    user_email = None
    try:
        from slack_orchestrator.callbacks import get_user_email_from_context

        user_email = get_user_email_from_context()
        if user_email:
            logger.info("adding_user_attribution_to_pr_update", user_email=user_email)
        else:
            logger.debug(
                "update_pull_request_description_user_email_not_available_in_context"
            )
    except ImportError:
        logger.debug(
            "update_pull_request_description_get_user_email_from_context_not_available"
        )
    except Exception as exc:
        logger.warning(
            "update_pull_request_description_error_getting_user_email_from_context",
            error=exc,
        )

    if user_email:
        body = append_pull_request_creator_attribution(body, user_email)

    if not repository or "/" not in repository:
        error_msg = f"Invalid repository format: '{repository}'. Expected 'owner/repo'."
        logger.error("error", message=error_msg)
        return f"Failed to update pull request description: {error_msg}"
    try:
        pr_number = int(pr_number)
    except (TypeError, ValueError):
        error_msg = f"Invalid pull request number: '{pr_number}'."
        logger.error("error", message=error_msg)
        return f"Failed to update pull request description: {error_msg}"
    if pr_number <= 0:
        error_msg = f"Pull request number must be positive, got {pr_number}."
        logger.error("error", message=error_msg)
        return f"Failed to update pull request description: {error_msg}"
    if not (body or "").strip():
        error_msg = "Pull request description cannot be empty."
        logger.error("error", message=error_msg)
        return f"Failed to update pull request description: {error_msg}"

    owner, repo = repository.split("/", 1)
    try:
        token = github_app_auth.installation_token(owner)
    except github_app_auth.GitHubAppAuthError as exc:
        logger.error(
            "github_app_pr_update_token_mint_failed",
            repository=repository,
            pr_number=pr_number,
            error=str(exc),
        )
        return f"Failed to update pull request description: {exc}"

    logger.info(
        "updating_pull_request_description_via_github_app_rest_api",
        repository=repository,
        pr_number=pr_number,
    )

    try:
        response = httpx.patch(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/pulls/{pr_number}",
            headers=_github_headers(token),
            json={"body": body},
            timeout=30,
        )
    except httpx.HTTPError as exc:
        logger.error(
            "github_rest_update_pr_description_request_failed",
            repository=repository,
            pr_number=pr_number,
            error=str(exc),
        )
        return (
            "Failed to update pull request description: "
            f"GitHub API request failed: {exc}"
        )

    if response.status_code == 200:
        pr = response.json()
        html_url = pr.get("html_url", "")
        logger.info(
            "successfully_updated_pull_request_description_via_rest_api",
            repository=repository,
            pr_number=pr_number,
            url=html_url,
        )
        return (
            f"Pull request description updated successfully #{pr_number}: {html_url}"
        ).strip()

    try:
        error_payload = response.json()
    except ValueError:
        error_payload = {"message": response.text}
    message = error_payload.get("message") or response.text or "unknown error"
    errors = error_payload.get("errors")
    if errors:
        message = f"{message}: {errors}"
    logger.error(
        "github_rest_update_pr_description_failed",
        repository=repository,
        pr_number=pr_number,
        status_code=response.status_code,
        message=message,
    )
    return (
        "Failed to update pull request description: GitHub API returned HTTP "
        f"{response.status_code}: {message}"
    )


@require_access(level="write")
def close_pull_request(repository: str, pr_number: int) -> str:
    """Close a pull request via REST using a GitHub App token.

    Prefer this over ``gh pr close``, which is blocked by the command allowlist.
    """
    if not repository or "/" not in repository:
        error_msg = f"Invalid repository format: '{repository}'. Expected 'owner/repo'."
        logger.error("error", message=error_msg)
        return f"Failed to close pull request: {error_msg}"
    try:
        pr_number = int(pr_number)
    except (TypeError, ValueError):
        error_msg = f"Invalid pull request number: '{pr_number}'."
        logger.error("error", message=error_msg)
        return f"Failed to close pull request: {error_msg}"
    if pr_number <= 0:
        error_msg = f"Pull request number must be positive, got {pr_number}."
        logger.error("error", message=error_msg)
        return f"Failed to close pull request: {error_msg}"

    owner, repo = repository.split("/", 1)
    try:
        token = github_app_auth.installation_token(owner)
    except github_app_auth.GitHubAppAuthError as exc:
        logger.error(
            "github_app_pr_close_token_mint_failed",
            repository=repository,
            pr_number=pr_number,
            error=str(exc),
        )
        return f"Failed to close pull request: {exc}"

    logger.info(
        "closing_pull_request_via_github_app_rest_api",
        repository=repository,
        pr_number=pr_number,
    )

    try:
        response = httpx.patch(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/pulls/{pr_number}",
            headers=_github_headers(token),
            json={"state": "closed"},
            timeout=30,
        )
    except httpx.HTTPError as exc:
        logger.error(
            "github_rest_close_pr_request_failed",
            repository=repository,
            pr_number=pr_number,
            error=str(exc),
        )
        return f"Failed to close pull request: GitHub API request failed: {exc}"

    if response.status_code == 200:
        pr = response.json()
        html_url = pr.get("html_url", "")
        logger.info(
            "successfully_closed_pull_request_via_rest_api",
            repository=repository,
            pr_number=pr_number,
            url=html_url,
        )
        return f"Pull request closed successfully #{pr_number}: {html_url}".strip()

    try:
        error_payload = response.json()
    except ValueError:
        error_payload = {"message": response.text}
    message = error_payload.get("message") or response.text or "unknown error"
    errors = error_payload.get("errors")
    if errors:
        message = f"{message}: {errors}"
    logger.error(
        "github_rest_close_pr_failed",
        repository=repository,
        pr_number=pr_number,
        status_code=response.status_code,
        message=message,
    )
    return (
        "Failed to close pull request: GitHub API returned HTTP "
        f"{response.status_code}: {message}"
    )


_CLOSING_KEYWORD_RE = r"(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)"


def _normalize_repository(repository: str) -> str:
    return repository.strip().strip("/").lower()


def _closing_keyword_for_issue(
    *, pr_repository: str, issue_repository: str, issue_number: int
) -> str:
    if _normalize_repository(pr_repository) == _normalize_repository(issue_repository):
        return f"Closes #{issue_number}"
    return f"Closes {issue_repository.strip()}#{issue_number}"


def _pr_body_has_closing_ref(
    body: str,
    *,
    issue_number: int,
    issue_repository: str,
    allow_bare_number: bool,
) -> bool:
    """True when *body* already has a GitHub closing keyword for this issue."""
    if not body:
        return False
    owner, _, repo = issue_repository.partition("/")
    owner_re = re.escape(owner)
    repo_re = re.escape(repo)
    patterns = [
        rf"\b{_CLOSING_KEYWORD_RE}\s*:?\s*{owner_re}/{repo_re}#{issue_number}\b",
        rf"\b{_CLOSING_KEYWORD_RE}\s*:?\s*https?://github\.com/{owner_re}/{repo_re}/issues/{issue_number}\b",
    ]
    if allow_bare_number:
        patterns.append(rf"\b{_CLOSING_KEYWORD_RE}\s*:?\s*#{issue_number}\b")
    return any(re.search(pattern, body, flags=re.IGNORECASE) for pattern in patterns)


def _github_rest_error_message(response: httpx.Response) -> str:
    try:
        error_payload = response.json()
    except ValueError:
        error_payload = {"message": response.text}
    message = error_payload.get("message") or response.text or "unknown error"
    errors = error_payload.get("errors")
    if errors:
        return f"{message}: {errors}"
    return str(message)


def _ensure_closing_keyword_in_pr_body(
    *,
    repository: str,
    pr_number: int,
    headers: dict[str, str],
    current_body: str,
    keyword: str,
    issue_number: int,
    issue_repository: str,
    allow_bare_number: bool,
) -> tuple[bool, str | None]:
    """Append *keyword* to the PR body unless the issue is already referenced.

    Returns ``(appended, error)``; ``(False, None)`` means already referenced.
    """
    if _pr_body_has_closing_ref(
        current_body,
        issue_number=issue_number,
        issue_repository=issue_repository,
        allow_bare_number=allow_bare_number,
    ):
        return False, None
    new_body = (
        f"{current_body.rstrip()}\n\n{keyword}\n"
        if current_body.strip()
        else f"{keyword}\n"
    )
    owner, repo = repository.split("/", 1)
    try:
        response = httpx.patch(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/pulls/{pr_number}",
            headers=headers,
            json={"body": new_body},
            timeout=30,
        )
    except httpx.HTTPError as exc:
        logger.error(
            "github_rest_link_pr_patch_failed",
            repository=repository,
            pr_number=pr_number,
            error=str(exc),
        )
        return False, f"GitHub API request failed: {exc}"
    if response.status_code != 200:
        message = _github_rest_error_message(response)
        logger.error(
            "github_rest_link_pr_patch_http_error",
            repository=repository,
            pr_number=pr_number,
            status_code=response.status_code,
            message=message,
        )
        return False, f"GitHub API returned HTTP {response.status_code}: {message}"
    return True, None


@require_access(level="write")
def link_pull_request_to_issue(
    repository: str,
    pr_number: int,
    issue_number: int,
    issue_repository: str = "",
) -> str:
    """Link a pull request to an issue, both in the body and the sidebar.

    Appends ``Closes #N`` (same repo) or ``Closes owner/repo#N`` (cross-repo) to
    the PR body so merging into the default branch closes the issue, and adds a
    manual closing reference via GraphQL so the link also shows in the issue
    Development sidebar for merged PRs and non-default base branches. The body
    append is skipped when a closing keyword for that issue is already present.
    """
    if not repository or "/" not in repository:
        error_msg = f"Invalid repository format: '{repository}'. Expected 'owner/repo'."
        logger.error("error", message=error_msg)
        return f"Failed to link pull request to issue: {error_msg}"
    issue_repo = (issue_repository or repository).strip()
    if not issue_repo or "/" not in issue_repo:
        error_msg = (
            f"Invalid issue repository format: '{issue_repository}'. "
            "Expected 'owner/repo'."
        )
        logger.error("error", message=error_msg)
        return f"Failed to link pull request to issue: {error_msg}"
    try:
        pr_number = int(pr_number)
        issue_number = int(issue_number)
    except (TypeError, ValueError):
        error_msg = (
            f"Invalid pull request or issue number: pr='{pr_number}', "
            f"issue='{issue_number}'."
        )
        logger.error("error", message=error_msg)
        return f"Failed to link pull request to issue: {error_msg}"
    if pr_number <= 0 or issue_number <= 0:
        error_msg = (
            "Pull request and issue numbers must be positive, "
            f"got pr={pr_number}, issue={issue_number}."
        )
        logger.error("error", message=error_msg)
        return f"Failed to link pull request to issue: {error_msg}"
    if (
        _normalize_repository(repository) == _normalize_repository(issue_repo)
        and pr_number == issue_number
    ):
        error_msg = (
            f"Cannot link pull request #{pr_number} to issue #{issue_number} "
            f"in {repository}: they are the same GitHub item."
        )
        logger.error("error", message=error_msg)
        return f"Failed to link pull request to issue: {error_msg}"

    owner, repo = repository.split("/", 1)
    issue_owner, issue_name = issue_repo.split("/", 1)
    try:
        token = github_app_auth.installation_token(owner)
        issue_token = (
            token
            if owner.lower() == issue_owner.lower()
            else github_app_auth.installation_token(issue_owner)
        )
    except github_app_auth.GitHubAppAuthError as exc:
        logger.error(
            "github_app_pr_link_issue_token_mint_failed",
            repository=repository,
            pr_number=pr_number,
            issue_number=issue_number,
            error=str(exc),
        )
        return f"Failed to link pull request to issue: {exc}"

    same_repo = _normalize_repository(repository) == _normalize_repository(issue_repo)
    keyword = _closing_keyword_for_issue(
        pr_repository=repository,
        issue_repository=issue_repo,
        issue_number=issue_number,
    )
    headers = _github_headers(token)
    issue_headers = _github_headers(issue_token)

    try:
        issue_response = httpx.get(
            f"{_github_api_base_url()}/repos/{issue_owner}/{issue_name}/issues/{issue_number}",
            headers=issue_headers,
            timeout=30,
        )
    except httpx.HTTPError as exc:
        logger.error(
            "github_rest_link_issue_lookup_failed",
            issue_repository=issue_repo,
            issue_number=issue_number,
            error=str(exc),
        )
        return f"Failed to link pull request to issue: GitHub API request failed: {exc}"
    if issue_response.status_code != 200:
        message = _github_rest_error_message(issue_response)
        logger.error(
            "github_rest_link_issue_lookup_http_error",
            issue_repository=issue_repo,
            issue_number=issue_number,
            status_code=issue_response.status_code,
            message=message,
        )
        return (
            "Failed to link pull request to issue: GitHub API returned HTTP "
            f"{issue_response.status_code} looking up issue "
            f"{issue_repo}#{issue_number}: {message}"
        )
    issue_payload = issue_response.json()
    if issue_payload.get("pull_request"):
        error_msg = f"{issue_repo}#{issue_number} is a pull request, not an issue."
        logger.error("error", message=error_msg)
        return f"Failed to link pull request to issue: {error_msg}"
    issue_id = issue_payload.get("node_id")
    if not issue_id:
        return "Failed to link pull request to issue: issue response has no node_id."

    try:
        pr_response = httpx.get(
            f"{_github_api_base_url()}/repos/{owner}/{repo}/pulls/{pr_number}",
            headers=headers,
            timeout=30,
        )
    except httpx.HTTPError as exc:
        logger.error(
            "github_rest_link_pr_lookup_failed",
            repository=repository,
            pr_number=pr_number,
            error=str(exc),
        )
        return f"Failed to link pull request to issue: GitHub API request failed: {exc}"
    if pr_response.status_code != 200:
        message = _github_rest_error_message(pr_response)
        logger.error(
            "github_rest_link_pr_lookup_http_error",
            repository=repository,
            pr_number=pr_number,
            status_code=pr_response.status_code,
            message=message,
        )
        return (
            "Failed to link pull request to issue: GitHub API returned HTTP "
            f"{pr_response.status_code} looking up pull request "
            f"{repository}#{pr_number}: {message}"
        )

    pr_payload = pr_response.json()
    html_url = pr_payload.get("html_url") or (
        f"https://github.com/{owner}/{repo}/pull/{pr_number}"
    )
    pr_id = pr_payload.get("node_id")
    if not pr_id:
        return "Failed to link pull request to issue: pull request response has no node_id."

    logger.info(
        "linking_pull_request_to_issue_via_github_graphql_api",
        repository=repository,
        pr_number=pr_number,
        issue_repository=issue_repo,
        issue_number=issue_number,
    )
    mutation = """
        mutation LinkPullRequestToIssue($issueId: ID!, $pullRequestIds: [ID!]!) {
          addCloseIssueReferences(
            input: {issueId: $issueId, pullRequestIds: $pullRequestIds}
          ) {
            issue { number url }
          }
        }
    """
    try:
        link_response = httpx.post(
            f"{_github_api_base_url()}/graphql",
            headers=issue_headers,
            json={
                "query": mutation,
                "variables": {
                    "issueId": issue_id,
                    "pullRequestIds": [pr_id],
                },
            },
            timeout=30,
        )
    except httpx.HTTPError as exc:
        logger.error(
            "github_graphql_link_pr_failed",
            repository=repository,
            pr_number=pr_number,
            error=str(exc),
        )
        return f"Failed to link pull request to issue: GitHub API request failed: {exc}"
    if link_response.status_code != 200:
        message = _github_rest_error_message(link_response)
        logger.error(
            "github_graphql_link_pr_http_error",
            repository=repository,
            pr_number=pr_number,
            status_code=link_response.status_code,
            message=message,
        )
        return (
            "Failed to link pull request to issue: GitHub API returned HTTP "
            f"{link_response.status_code}: {message}"
        )

    try:
        link_payload = link_response.json()
    except ValueError:
        return "Failed to link pull request to issue: invalid GitHub GraphQL response."
    if errors := link_payload.get("errors"):
        return f"Failed to link pull request to issue: GitHub GraphQL errors: {errors}"
    linked_issue = (
        (link_payload.get("data") or {}).get("addCloseIssueReferences") or {}
    ).get("issue") or {}
    if linked_issue.get("number") != issue_number:
        return "Failed to link pull request to issue: GitHub did not confirm the link."

    appended, body_error = _ensure_closing_keyword_in_pr_body(
        repository=repository,
        pr_number=pr_number,
        headers=headers,
        current_body=pr_payload.get("body") or "",
        keyword=keyword,
        issue_number=issue_number,
        issue_repository=issue_repo,
        allow_bare_number=same_repo,
    )
    if body_error:
        body_note = f' but "{keyword}" could not be added to the PR body: {body_error}'
    elif appended:
        body_note = f' and via "{keyword}" in the PR body'
    else:
        body_note = f' (the PR body already referenced "{keyword}")'

    logger.info(
        "successfully_linked_pull_request_to_issue",
        repository=repository,
        pr_number=pr_number,
        issue_repository=issue_repo,
        issue_number=issue_number,
        url=html_url,
        closing_keyword_appended=appended,
        closing_keyword_error=body_error,
    )
    merge_note = (
        " Merging it into the default branch will close the issue."
        if pr_payload.get("state") == "open"
        else ""
    )
    return (
        f"Pull request #{pr_number} linked to {issue_repo}#{issue_number} "
        f"in the Development sidebar{body_note}: {html_url}.{merge_note}"
    )
