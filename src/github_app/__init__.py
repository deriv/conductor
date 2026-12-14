"""GitHub App authentication — single source of truth for GitHub credentials.

Replaces the static ``GH_TOKEN`` PAT and SSH deploy keys used throughout this
codebase with short-lived, narrowly-scoped GitHub App installation tokens.
See ``docs/core_automation/github-app-setup-guide.md`` for one-time setup.
"""

from src.github_app.auth import (
    GITHUB_API_VERSION,
    GitHubAppAuthError,
    GitHubAppConfigError,
    github_app,
)
from src.github_app.git_credentials import git_auth_header

__all__ = [
    "GitHubAppAuthError",
    "GitHubAppConfigError",
    "GITHUB_API_VERSION",
    "git_auth_header",
    "github_app",
]
