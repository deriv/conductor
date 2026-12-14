"""Utility functions for the Slack bot."""

import re

# Code-block convention: used so orchestrator and agents can identify code in messages
CODE_BLOCK_OPEN_TAG = "[CODE_BLOCK"
CODE_BLOCK_CLOSE_TAG = "[/CODE_BLOCK]"


def normalize_code_blocks(text: str) -> str:
    r"""Convert markdown code blocks (```...```) to explicit [CODE_BLOCK]...[/CODE_BLOCK] format.

    Parses ```optional_lang\\ncontent\\n``` and rewrites to:
    [CODE_BLOCK language="optional_lang"]\\ncontent\\n[/CODE_BLOCK]

    This allows the orchestrator and sub-agents to unambiguously identify code in user
    messages. Language is preserved when present (e.g. ```python); otherwise "plaintext"
    is used.

    Args:
        text: User message that may contain markdown code blocks.

    Returns:
        Text with all ```...``` blocks replaced by [CODE_BLOCK language="..."]...[/CODE_BLOCK].
        If no code blocks are found, returns the original string unchanged.

    """
    if not text or "```" not in text:
        return text

    result: list[str] = []
    i = 0
    while i < len(text):
        open_idx = text.find("```", i)
        if open_idx == -1:
            result.append(text[i:])
            break
        result.append(text[i:open_idx])
        start = open_idx + 3
        end_of_line = text.find("\n", start)
        if end_of_line == -1:
            end_of_line = len(text)
        lang_line = text[start:end_of_line].strip()
        if lang_line:
            lang = re.sub(r"[^a-zA-Z0-9_+-]", "", lang_line)[:64] or "plaintext"
        else:
            lang = "plaintext"
        content_start = end_of_line + 1 if end_of_line < len(text) else len(text)
        close_idx = text.find("```", content_start)
        if close_idx == -1:
            result.append(text[open_idx:])
            break
        content = text[content_start:close_idx]
        if content and not content.endswith("\n"):
            content += "\n"
        result.append(
            f'\n{CODE_BLOCK_OPEN_TAG} language="{lang}"]\n{content}{CODE_BLOCK_CLOSE_TAG}\n'
        )
        i = close_idx + 3

    return "".join(result)


def humanize_tool_name(tool_name: str) -> str:
    """Convert a technical tool/function name into a human-readable activity description.

    Args:
        tool_name: The technical name of the tool being called

    Returns:
        A human-readable description of what the tool does

    Examples:
        >>> humanize_tool_name("search_files")
        "searching through files"
        >>> humanize_tool_name("read_file")
        "reading a file"
        >>> humanize_tool_name("github_create_pr")
        "creating a pull request"

    """
    # Common tool name mappings to human-readable descriptions
    tool_mappings = {
        # File operations
        "read_file": "reading a file",
        "write_file": "writing to a file",
        "create_file": "creating a file",
        "delete_file": "deleting a file",
        "list_files": "listing files",
        "search_files": "searching through files",
        "find_files": "finding files",
        "file_search": "searching for files",
        # GitHub operations
        "github_create_pr": "creating a pull request",
        "github_create_pull_request": "creating a pull request",
        "create_pr": "creating a pull request",
        "create_pull_request": "creating a pull request",
        "update_pull_request_description": "updating a pull request description",
        "github_get_pr": "checking pull request details",
        "get_pr": "checking pull request details",
        "github_update_pr": "updating a pull request",
        "update_pr": "updating a pull request",
        "github_merge_pr": "merging a pull request",
        "merge_pr": "merging a pull request",
        "github_create_branch": "creating a branch",
        "create_branch": "creating a branch",
        "github_commit": "committing changes",
        "commit_changes": "committing changes",
        "github_search": "searching GitHub",
        "search_repos": "searching repositories",
        "clone_repo": "cloning a repository",
        "fork_repo": "forking a repository",
        # Code operations
        "run_tests": "running tests",
        "execute_tests": "running tests",
        "npm_test": "running npm tests",
        "test_runner": "running tests",
        "lint_code": "checking code quality",
        "format_code": "formatting code",
        "analyze_code": "analyzing code",
        "review_code": "reviewing code",
        # Database operations
        "query_database": "querying the database",
        "db_query": "querying the database",
        "execute_sql": "running database query",
        "create_migration": "creating a migration",
        "run_migration": "running database migration",
        "rollback_migration": "rolling back migration",
        "validate_schema": "validating database schema",
        # Business rules operations
        "get_rule": "retrieving business rule",
        "search_rules": "searching business rules",
        "list_rules": "listing business rules",
        "validate_rule": "validating business rule",
        "create_rule": "creating business rule",
        "update_rule": "updating business rule",
        "delete_rule": "deleting business rule",
        # Documentation/RAG operations
        "search_docs": "searching documentation",
        "get_documentation": "retrieving documentation",
        "rag_search": "searching knowledge base",
        "retrieve_context": "gathering context",
        "semantic_search": "searching for relevant information",
        # Command execution
        "run_command": "running command",
        "execute_command": "executing command",
        "shell_command": "running shell command",
        "bash_command": "running bash command",
        # General operations
        "search": "searching",
        "create": "creating",
        "update": "updating",
        "delete": "deleting",
        "list": "listing",
        "get": "retrieving information",
        "fetch": "fetching data",
        "validate": "validating",
        "check": "checking",
        "verify": "verifying",
        "analyze": "analyzing",
        "process": "processing",
    }

    # Try exact match first
    tool_lower = tool_name.lower()
    if tool_lower in tool_mappings:
        return tool_mappings[tool_lower]

    # Try to find partial matches
    for key, value in tool_mappings.items():
        if key in tool_lower:
            return value

    # If no mapping found, convert snake_case/camelCase to readable format
    # Replace underscores with spaces
    readable = tool_name.replace("_", " ")
    # Add spaces before capital letters in camelCase
    readable = re.sub(r"([a-z])([A-Z])", r"\1 \2", readable)
    # Convert to lowercase and add -ing if appropriate
    readable = readable.lower()

    # Add "working on" prefix for unknown tools
    return f"working on {readable}"


def format_tool_status(tool_name: str, args: dict | None = None) -> str:
    """Format a complete status message for a tool call.

    Args:
        tool_name: The technical name of the tool being called
        args: Optional dictionary of tool arguments (for context)

    Returns:
        A complete, human-readable status message

    Examples:
        >>> format_tool_status("read_file", {"path": "config.yaml"})
        "reading a file..."
        >>> format_tool_status("create_pr")
        "creating a pull request..."

    """
    action = humanize_tool_name(tool_name)

    # Capitalize first letter
    action = action[0].upper() + action[1:] if action else "Processing"

    # Add ellipsis to indicate ongoing action
    return f"{action}..."
