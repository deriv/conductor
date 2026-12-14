"""Validate the Code Reviewer clone path using GitHub App installation tokens.

This script is designed for both GitHub Actions and local use. It exercises
two clone paths so a broken App installation or executor config surfaces
here instead of deep inside a real PR review run:

1. ``clone_repository`` — the same tool the Code Reviewer agent uses. This
   always executes inside the code-executor container, which self-mints its
   own installation token (see ``code_executor/github_app_auth.py``); this
   script passes a plain ``owner/repo`` slug and never touches a token for
   this path.
2. A direct local ``git clone`` over HTTPS, authenticated with an
   installation token minted here via ``src.utils.github_app_auth`` — this
   validates that the App itself (private key + installation) is healthy,
   independent of the executor.

Expected env vars:
- GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY (required — see src/config/settings.py)
- CLONE_VALIDATION_REPOSITORY (optional, default: your-org/conductor)
- CLONE_VALIDATION_BRANCH (optional, default: master)

Example:
    uv run python scripts/review/validate_code_review_clone.py
    uv run python scripts/review/validate_code_review_clone.py \
        --repository your-org/conductor \
        --branch master
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess  # nosec B404
import sys
import tempfile
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv

from src.logging import get_logger
from src.tools.github_review import (
    create_code_reviewer_access_validator,
    create_review_github_tools,
)
from src.utils import github_app_auth
from src.utils.session_workspace import (
    bind_session_workspace,
    release_session_workspace,
)

load_dotenv(os.getenv("ENV_FILE", ".env"))

logger = get_logger(__name__)

_DEFAULT_REPOSITORY = "your-org/conductor"
_DEFAULT_BRANCH = "master"
_ASKPASS_TOKEN_ENV = "GIT_ASKPASS_TOKEN"  # nosec B105 - env var name, not a credential
_ASKPASS_SCRIPT = """#!/bin/sh
case "$1" in
    Username*) echo "x-access-token" ;;
    *) echo "$GIT_ASKPASS_TOKEN" ;;
esac
"""
_TOKEN_IN_URL_RE = re.compile(r"x-access-token:[^@\s]+@")


def _format_command(command: list[str]) -> str:
    return " ".join(
        _TOKEN_IN_URL_RE.sub("x-access-token:<redacted>@", arg) for arg in command
    )


def _run_checked(
    command: list[str],
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    result = subprocess.run(  # nosec B603
        command,
        capture_output=True,
        text=True,
        check=False,
        cwd=cwd,
        timeout=300,
        env=env,
    )
    if result.returncode != 0:
        stderr = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(
            f"Command failed (exit {result.returncode}): {_format_command(command)}\n"
            f"{stderr}"
        )
    return result.stdout.strip()


def _clone_failed(result: str) -> bool:
    return result.startswith("Failed") or result.startswith("Access denied")


def validate_clone(repository: str, branch: str, depth: int = 1) -> str:
    """Run the same gh-backed clone tool used by the Code Reviewer agent.

    ``clone_repository`` executes entirely inside the code-executor
    container (see ``src/tools/github_review.py``), so this validation needs
    a bound session workspace like a real agent request would have. The
    executor mints its own installation token for the clone; this script
    supplies no credentials.
    """
    github_tools = create_review_github_tools(create_code_reviewer_access_validator())

    session_id = f"clone-validation-{uuid.uuid4().hex[:12]}"
    bind_session_workspace(session_id)
    repo_path: str | None = None
    try:
        repo_path = github_tools.clone_repository(
            repository, branch=branch, depth=depth
        )
        if _clone_failed(repo_path):
            raise RuntimeError(repo_path)
        return repo_path
    finally:
        if repo_path and not _clone_failed(repo_path):
            github_tools.cleanup_repository(repo_path)
        release_session_workspace()


def validate_git_clone(
    repository: str,
    branch: str,
    clone_root: Path,
    depth: int = 1,
) -> str:
    """Validate a direct `git clone` over HTTPS using a minted App token."""
    owner = repository.split("/", 1)[0]
    token = github_app_auth.installation_token(owner)
    https_repo_url = f"https://github.com/{repository}.git"

    repo_name = repository.rsplit("/", maxsplit=1)[-1]
    destination = clone_root / repo_name
    clone_root.mkdir(parents=True, exist_ok=True)

    command = ["git", "-c", "credential.helper=", "clone"]
    if depth > 0:
        command.extend(["--depth", str(depth)])
    if branch:
        command.extend(["--branch", branch, "--single-branch"])
    command.extend([https_repo_url, str(destination)])

    logger.info(
        "running_direct_git_clone",
        repository=repository,
        branch=branch,
        working_directory=str(clone_root),
    )
    fd, askpass_path = tempfile.mkstemp(prefix="git-askpass-", suffix=".sh")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(_ASKPASS_SCRIPT)
        os.chmod(askpass_path, stat.S_IRWXU)
        env = {
            **os.environ,
            "GIT_ASKPASS": askpass_path,
            _ASKPASS_TOKEN_ENV: token,
            "GIT_TERMINAL_PROMPT": "0",
        }
        _run_checked(command, cwd=str(clone_root), env=env)
    finally:
        try:
            os.remove(askpass_path)
        except OSError:
            pass
    logger.info("direct_git_clone_succeeded", repo_path=str(destination))
    return str(destination)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate the Code Reviewer App-token HTTPS clone path."
    )
    parser.add_argument(
        "--repository",
        default=os.getenv("CLONE_VALIDATION_REPOSITORY", _DEFAULT_REPOSITORY),
        help="Repository to clone, e.g. your-org/conductor",
    )
    parser.add_argument(
        "--branch",
        default=os.getenv("CLONE_VALIDATION_BRANCH", _DEFAULT_BRANCH),
        help="Branch to clone",
    )
    parser.add_argument(
        "--depth",
        type=int,
        default=1,
        help="Clone depth (default: 1)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        if not github_app_auth.is_app_configured():
            raise RuntimeError(
                "GitHub App is not configured: set GITHUB_APP_ID and "
                "GITHUB_APP_PRIVATE_KEY."
            )
        with tempfile.TemporaryDirectory(prefix="code_review_clone_https_") as temp_dir:
            temp_path = Path(temp_dir)
            gh_repo_path = validate_clone(
                args.repository, args.branch, depth=args.depth
            )
            git_repo_path = validate_git_clone(
                args.repository,
                args.branch,
                temp_path / "git-clone",
                depth=args.depth,
            )
            print(
                "Clone validation succeeded for repository="
                f"{args.repository} branch={args.branch} "
                f"gh_repo_path={gh_repo_path} git_repo_path={git_repo_path}"
            )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"Clone validation failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
