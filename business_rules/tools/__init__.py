"""Tools for the business rules agent."""

from src.tools.command_line_allowed_paths import create_run_command_with_pr_redirect
from src.tools.file_system_allowed_paths import (
    read_text_file,
)
from src.tools.github_write_allowed_paths import (
    apply_patch,
    clone_repository,
    create_branch,
    create_pull_request,
    push_files,
    update_pull_request_description,
)

from .zen_engine import validate_rules_file

run_command = create_run_command_with_pr_redirect(
    create_pull_request,
    update_pull_request_description,
)

__all__ = [
    "validate_rules_file",
    "run_command",
    "read_text_file",
    "apply_patch",
    "clone_repository",
    "create_branch",
    "push_files",
]
