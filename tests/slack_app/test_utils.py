"""Tests for slack_app utility functions."""

from slack_app.utils import (
    format_tool_status,
    humanize_tool_name,
    normalize_code_blocks,
)


class TestHumanizeToolName:
    """Tests for humanize_tool_name function."""

    def test_file_operations(self) -> None:
        """Test file operation tool names are humanized correctly."""
        assert humanize_tool_name("read_file") == "reading a file"  # nosec
        assert humanize_tool_name("write_file") == "writing to a file"  # nosec
        assert humanize_tool_name("search_files") == "searching through files"  # nosec
        assert humanize_tool_name("list_files") == "listing files"  # nosec

    def test_github_operations(self) -> None:
        """Test GitHub operation tool names are humanized correctly."""
        assert humanize_tool_name("github_create_pr") == "creating a pull request"  # nosec
        assert humanize_tool_name("create_pull_request") == "creating a pull request"  # nosec
        assert humanize_tool_name("github_merge_pr") == "merging a pull request"  # nosec
        assert humanize_tool_name("clone_repo") == "cloning a repository"  # nosec
        assert humanize_tool_name("github_commit") == "committing changes"  # nosec

    def test_code_operations(self) -> None:
        """Test code operation tool names are humanized correctly."""
        assert humanize_tool_name("run_tests") == "running tests"  # nosec
        assert humanize_tool_name("npm_test") == "running npm tests"  # nosec
        assert humanize_tool_name("lint_code") == "checking code quality"  # nosec
        assert humanize_tool_name("review_code") == "reviewing code"  # nosec

    def test_database_operations(self) -> None:
        """Test database operation tool names are humanized correctly."""
        assert humanize_tool_name("query_database") == "querying the database"  # nosec
        assert humanize_tool_name("execute_sql") == "running database query"  # nosec
        assert humanize_tool_name("create_migration") == "creating a migration"  # nosec
        assert humanize_tool_name("validate_schema") == "validating database schema"  # nosec

    def test_business_rules_operations(self) -> None:
        """Test business rules operation tool names are humanized correctly."""
        assert humanize_tool_name("get_rule") == "retrieving business rule"  # nosec
        assert humanize_tool_name("search_rules") == "searching business rules"  # nosec
        assert humanize_tool_name("validate_rule") == "validating business rule"  # nosec
        assert humanize_tool_name("create_rule") == "creating business rule"  # nosec

    def test_documentation_operations(self) -> None:
        """Test documentation/RAG operation tool names are humanized correctly."""
        assert humanize_tool_name("search_docs") == "searching documentation"  # nosec
        assert humanize_tool_name("rag_search") == "searching knowledge base"  # nosec
        assert humanize_tool_name("retrieve_context") == "gathering context"  # nosec

    def test_command_operations(self) -> None:
        """Test command execution tool names are humanized correctly."""
        assert humanize_tool_name("run_command") == "running command"  # nosec
        assert humanize_tool_name("execute_command") == "executing command"  # nosec
        assert humanize_tool_name("shell_command") == "running shell command"  # nosec

    def test_general_operations(self) -> None:
        """Test general operation tool names are humanized correctly."""
        assert humanize_tool_name("search") == "searching"  # nosec
        assert humanize_tool_name("create") == "creating"  # nosec
        assert humanize_tool_name("update") == "updating"  # nosec
        assert humanize_tool_name("validate") == "validating"  # nosec
        assert humanize_tool_name("analyze") == "analyzing"  # nosec

    def test_case_insensitive(self) -> None:
        """Test that tool name matching is case insensitive."""
        assert humanize_tool_name("READ_FILE") == "reading a file"  # nosec
        assert humanize_tool_name("Read_File") == "reading a file"  # nosec
        assert humanize_tool_name("GITHUB_CREATE_PR") == "creating a pull request"  # nosec

    def test_partial_matching(self) -> None:
        """Test that partial tool name matching works."""
        assert "pull request" in humanize_tool_name("my_create_pr_tool")  # nosec
        assert "file" in humanize_tool_name("custom_read_file_handler")  # nosec

    def test_unknown_tool_snake_case(self) -> None:
        """Test unknown tool names in snake_case are converted to readable format."""
        result = humanize_tool_name("some_unknown_tool")
        assert "some unknown tool" in result or "working on" in result  # nosec

    def test_unknown_tool_camel_case(self) -> None:
        """Test unknown tool names in camelCase are converted to readable format."""
        result = humanize_tool_name("someUnknownTool")
        assert "some unknown tool" in result or "working on" in result  # nosec


class TestFormatToolStatus:
    """Tests for format_tool_status function."""

    def test_basic_formatting(self) -> None:
        """Test basic tool status formatting."""
        status = format_tool_status("read_file")
        assert status == "Reading a file..."  # nosec
        assert status[0].isupper()  # nosec
        assert status.endswith("...")  # nosec

    def test_with_arguments(self) -> None:
        """Test tool status formatting with arguments."""
        status = format_tool_status("read_file", {"path": "config.yaml"})
        assert status == "Reading a file..."  # nosec
        assert status[0].isupper()  # nosec
        assert status.endswith("...")  # nosec

    def test_multiple_tools(self) -> None:
        """Test formatting for various tools."""
        assert format_tool_status("github_create_pr") == "Creating a pull request..."  # nosec
        assert format_tool_status("run_tests") == "Running tests..."  # nosec
        assert format_tool_status("search_docs") == "Searching documentation..."  # nosec
        assert format_tool_status("validate_schema") == "Validating database schema..."  # nosec

    def test_capitalization(self) -> None:
        """Test that first letter is always capitalized."""
        tools = [
            "read_file",
            "search_files",
            "create_pr",
            "run_tests",
            "validate_rule",
        ]
        for tool in tools:
            status = format_tool_status(tool)
            assert status[0].isupper(), f"First letter not capitalized for {tool}"  # nosec

    def test_ellipsis_present(self) -> None:
        """Test that all statuses end with ellipsis."""
        tools = [
            "read_file",
            "search_files",
            "create_pr",
            "run_tests",
            "validate_rule",
        ]
        for tool in tools:
            status = format_tool_status(tool)
            assert status.endswith("..."), f"Missing ellipsis for {tool}"  # nosec

    def test_unknown_tool(self) -> None:
        """Test formatting for unknown tools."""
        status = format_tool_status("totally_unknown_custom_tool")
        assert status[0].isupper()  # nosec
        assert status.endswith("...")  # nosec
        assert len(status) > 3  # nosec


class TestNormalizeCodeBlocks:
    """Tests for normalize_code_blocks (markdown ``` to [CODE_BLOCK] conversion)."""

    def test_returns_unchanged_when_no_backticks(self) -> None:
        """Text without code blocks is returned unchanged."""
        text = "Please review this PR."
        assert normalize_code_blocks(text) == text  # nosec

    def test_single_block_with_language(self) -> None:
        """Single ```lang...``` block is converted to [CODE_BLOCK]."""
        text = "Check this:\n```python\ndef foo():\n    pass\n```"
        out = normalize_code_blocks(text)
        assert "[CODE_BLOCK" in out and "[/CODE_BLOCK]" in out  # nosec
        assert 'language="python"' in out  # nosec
        assert "def foo():" in out and "pass" in out  # nosec

    def test_single_block_no_language(self) -> None:
        """Block without language uses plaintext."""
        text = "Snippet:\n```\nhello\n```"
        out = normalize_code_blocks(text)
        assert 'language="plaintext"' in out  # nosec
        assert "hello" in out  # nosec

    def test_multiple_blocks(self) -> None:
        """Multiple code blocks are each converted."""
        text = "First:\n```js\n1\n```\nSecond:\n```sql\nSELECT 1;\n```"
        out = normalize_code_blocks(text)
        assert out.count("[CODE_BLOCK") == 2  # nosec
        assert out.count("[/CODE_BLOCK]") == 2  # nosec
        assert "1" in out and "SELECT 1;" in out  # nosec

    def test_empty_string(self) -> None:
        """Empty string is returned unchanged."""
        assert normalize_code_blocks("") == ""  # nosec

    def test_unclosed_block_kept_as_literal(self) -> None:
        """Unclosed ``` leaves the rest of the text as-is."""
        text = "Start ```python\ncode"
        out = normalize_code_blocks(text)
        assert "```python" in out  # nosec
        assert "code" in out  # nosec


class TestIntegration:
    """Integration tests for the utility functions."""

    def test_realistic_workflow(self) -> None:
        """Test a realistic workflow with multiple tool calls."""
        tools = [
            ("search_files", "Searching through files..."),
            ("read_file", "Reading a file..."),
            ("github_create_branch", "Creating a branch..."),
            ("github_commit", "Committing changes..."),
            ("run_tests", "Running tests..."),
            ("github_create_pr", "Creating a pull request..."),
        ]

        for tool_name, expected_status in tools:
            status = format_tool_status(tool_name)
            assert status == expected_status, f"Mismatch for {tool_name}"  # nosec

    def test_all_statuses_are_user_friendly(self) -> None:
        """Test that all generated statuses are user-friendly (no underscores, technical jargon)."""
        tools = [
            "read_file",
            "github_create_pr",
            "run_command",
            "search_rules",
            "validate_schema",
        ]

        for tool in tools:
            status = format_tool_status(tool)
            # Should not contain underscores or overly technical terms
            assert "_" not in status  # nosec
            assert status[0].isupper()  # nosec
            assert status.endswith("...")  # nosec
            # Should be reasonably short and clear
            assert len(status) < 100  # nosec
