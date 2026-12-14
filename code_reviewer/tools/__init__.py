"""Review agent tool modules."""

from src.tools.file_system_review_strict import (
    create_directory,
    delete_file,
    directory_tree,
    edit_file,
    get_file_info,
    list_directory_with_sizes,
    move_file,
    read_media_file,
    read_text_file,
    search_files,
    write_file,
)
from src.tools.github_review import (
    create_code_reviewer_access_validator,
    create_review_github_tools,
)

_github = create_review_github_tools(create_code_reviewer_access_validator())
add_pull_request_comment = _github.add_pull_request_comment
checkout_pull_request = _github.checkout_pull_request
cleanup_repository = _github.cleanup_repository
clone_repository = _github.clone_repository
get_pull_request_comments = _github.get_pull_request_comments
get_pull_request_diff = _github.get_pull_request_diff
get_pull_request_files = _github.get_pull_request_files
get_pull_request_info = _github.get_pull_request_info
review_pull_request = _github.review_pull_request

__all__ = [
    # PR Information Tools
    "get_pull_request_info",
    "get_pull_request_files",
    "get_pull_request_diff",
    "get_pull_request_comments",
    # PR Review & Comment Tools
    "add_pull_request_comment",
    "review_pull_request",
    # Repository Access Tools
    "checkout_pull_request",
    "clone_repository",
    "cleanup_repository",
    # File System Tools
    "read_text_file",
    "search_files",
    "read_media_file",
    "write_file",
    "edit_file",
    "get_file_info",
    "move_file",
    "delete_file",
    "create_directory",
    "list_directory_with_sizes",
    "directory_tree",
]
