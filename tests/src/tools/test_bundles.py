"""Tests for shared tool bundle composition helpers."""

import inspect
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from unittest.mock import patch

from src.tools.bundles import (
    _is_safe_skill_name,
    agent_utilities_bundle,
    combine_tool_bundles,
    csv_batch_bundle,
    documentation_bundle,
    filesystem_readonly_bundle,
    filesystem_write_bundle,
    github_issue_bundle,
    github_read_bundle,
    github_review_bundle,
    github_write_bundle,
    large_file_bundle,
)


def _names(tools: list) -> list[str | None]:
    return [getattr(tool, "__name__", None) for tool in tools]


def test_github_review_bundle_reads_namespace_in_canonical_order() -> None:
    """Review bundle should pull the canonical tool set from a namespace."""
    namespace = SimpleNamespace(
        get_pull_request_info=object(),
        get_pull_request_files=object(),
        get_pull_request_diff=object(),
        get_pull_request_comments=object(),
        get_pull_request_reviews=object(),
        add_pull_request_comment=object(),
        review_pull_request=object(),
        checkout_pull_request=object(),
        clone_repository=object(),
        cleanup_repository=object(),
    )

    result = github_review_bundle(tool_namespace=namespace)

    assert result == [  # nosec
        namespace.get_pull_request_info,
        namespace.get_pull_request_files,
        namespace.get_pull_request_diff,
        namespace.get_pull_request_comments,
        namespace.get_pull_request_reviews,
        namespace.add_pull_request_comment,
        namespace.review_pull_request,
        namespace.checkout_pull_request,
        namespace.clone_repository,
        namespace.cleanup_repository,
    ]


def test_filesystem_readonly_bundle_reads_namespace_in_canonical_order() -> None:
    """Readonly filesystem bundle should pull canonical members from a namespace."""
    namespace = SimpleNamespace(
        read_text_file=object(),
        search_files=object(),
        read_media_file=object(),
        get_file_info=object(),
        list_directory_with_sizes=object(),
        directory_tree=object(),
    )

    result = filesystem_readonly_bundle(tool_namespace=namespace)

    assert result == [  # nosec
        namespace.read_text_file,
        namespace.search_files,
        namespace.read_media_file,
        namespace.get_file_info,
        namespace.list_directory_with_sizes,
        namespace.directory_tree,
    ]


def test_github_read_bundle_uses_shared_defaults() -> None:
    """Read GitHub bundle should expose clone and checkout tools."""
    result = github_read_bundle()

    assert _names(result) == [  # nosec
        "clone_repository",
        "checkout_commit",
        "switch_branch",
    ]
    assert all(inspect.iscoroutinefunction(tool) for tool in result)  # nosec


def test_github_read_bundle_supports_overrides_and_extras() -> None:
    """Read GitHub bundle should support narrow overrides and extras."""
    custom_clone = object()
    extra_tool = object()

    result = github_read_bundle(
        clone_repository=custom_clone,
        extras=[extra_tool],
    )

    assert result[0] is custom_clone  # nosec
    assert result[1].__name__ == "checkout_commit"  # nosec
    assert inspect.iscoroutinefunction(result[1])  # nosec
    assert result[2].__name__ == "switch_branch"  # nosec
    assert inspect.iscoroutinefunction(result[2])  # nosec
    assert result[3] is extra_tool  # nosec


def test_github_read_bundle_reads_namespace_in_canonical_order() -> None:
    """Read GitHub bundle should pull canonical members from a custom namespace."""
    namespace = SimpleNamespace(
        clone_repository=object(),
        checkout_commit=object(),
        switch_branch=object(),
    )

    result = github_read_bundle(tool_namespace=namespace)

    assert result == [  # nosec
        namespace.clone_repository,
        namespace.checkout_commit,
        namespace.switch_branch,
    ]


def test_github_write_bundle_uses_shared_defaults() -> None:
    """Write GitHub bundle should expose the shared default workflow (no fork step)."""
    result = github_write_bundle()

    assert _names(result) == [  # nosec
        "clone_repository",
        "switch_branch",
        "create_branch",
        "push_files",
        "create_pull_request",
        "update_pull_request_description",
    ]
    assert all(inspect.iscoroutinefunction(tool) for tool in result)  # nosec


def test_github_write_bundle_supports_overrides_and_extras() -> None:
    """Write GitHub bundle should support narrow overrides around the defaults."""
    custom_clone = object()
    extra_tool = object()

    result = github_write_bundle(
        clone_repository=custom_clone,
        extras=[extra_tool],
    )

    assert result[0] is custom_clone  # nosec
    assert _names(result[1:6]) == [  # nosec
        "switch_branch",
        "create_branch",
        "push_files",
        "create_pull_request",
        "update_pull_request_description",
    ]
    assert result[-1] is extra_tool  # nosec


def test_github_write_bundle_supports_excluding_clone() -> None:
    """Write GitHub bundle should support omitting the clone step entirely."""
    result = github_write_bundle(include_clone=False)

    assert _names(result) == [  # nosec
        "switch_branch",
        "create_branch",
        "push_files",
        "create_pull_request",
        "update_pull_request_description",
    ]


def test_github_issue_bundle_uses_shared_defaults() -> None:
    """Issue bundle should default to the canonical discovery_agent namespace."""
    result = github_issue_bundle()

    assert _names(result) == [  # nosec
        "list_github_issues",
        "fetch_github_issue",
        "list_github_labels",
        "create_github_label",
        "create_github_issue",
        "assign_github_issue",
        "comment_on_github_issue",
        "close_github_issue",
    ]
    assert all(inspect.iscoroutinefunction(tool) for tool in result)  # nosec


def test_github_issue_bundle_reads_namespace_in_canonical_order() -> None:
    """Issue bundle should pull canonical members from a custom namespace."""
    namespace = SimpleNamespace(
        list_github_issues=object(),
        fetch_github_issue=object(),
        list_github_labels=object(),
        create_github_label=object(),
        create_github_issue=object(),
        assign_github_issue=object(),
        comment_on_github_issue=object(),
        close_github_issue=object(),
    )

    result = github_issue_bundle(tool_namespace=namespace)

    assert result == [  # nosec
        namespace.list_github_issues,
        namespace.fetch_github_issue,
        namespace.list_github_labels,
        namespace.create_github_label,
        namespace.create_github_issue,
        namespace.assign_github_issue,
        namespace.comment_on_github_issue,
        namespace.close_github_issue,
    ]


def test_github_issue_bundle_supports_create_override_and_extras() -> None:
    """Issue bundle should support a create_github_issue override plus extras."""
    custom_create = object()
    extra_tool = object()

    result = github_issue_bundle(
        create_github_issue=custom_create,
        extras=[extra_tool],
    )

    assert result[4] is custom_create  # nosec
    assert result[-1] is extra_tool  # nosec
    assert _names(result[:4]) == [  # nosec
        "list_github_issues",
        "fetch_github_issue",
        "list_github_labels",
        "create_github_label",
    ]
    assert _names(result[5:-1]) == [  # nosec
        "assign_github_issue",
        "comment_on_github_issue",
        "close_github_issue",
    ]


def test_github_issue_bundle_supports_fetch_override() -> None:
    custom_fetch = object()
    result = github_issue_bundle(fetch_github_issue=custom_fetch)
    assert result[1] is custom_fetch  # nosec


def test_filesystem_write_bundle_uses_shared_defaults() -> None:
    """Write filesystem bundle should expose the shared default workflow."""
    result = filesystem_write_bundle()

    assert _names(result) == [  # nosec
        "read_text_file",
        "search_files",
        "write_file",
        "edit_file",
        "create_directory",
        "move_file",
        "delete_file",
        "directory_tree",
    ]
    assert all(inspect.iscoroutinefunction(tool) for tool in result)  # nosec


def test_filesystem_write_bundle_reads_namespace_in_canonical_order() -> None:
    """Write filesystem bundle should support policy-specific namespaces."""
    namespace = SimpleNamespace(
        read_text_file=object(),
        search_files=object(),
        write_file=object(),
        edit_file=object(),
        create_directory=object(),
        move_file=object(),
        delete_file=object(),
        directory_tree=object(),
    )

    result = filesystem_write_bundle(tool_namespace=namespace)

    assert result == [  # nosec
        namespace.read_text_file,
        namespace.search_files,
        namespace.write_file,
        namespace.edit_file,
        namespace.create_directory,
        namespace.move_file,
        namespace.delete_file,
        namespace.directory_tree,
    ]


def test_documentation_bundle_preserves_order() -> None:
    """Documentation bundle should preserve caller-provided order."""
    tool_a = object()
    tool_b = object()

    result = documentation_bundle(tool_a, tool_b)

    assert result == [tool_a, tool_b]  # nosec


def test_agent_utilities_bundle_contains_shared_tools() -> None:
    """agent_utilities_bundle should expose the ClickUp, chart, and card tools."""
    result = agent_utilities_bundle()
    names = _names(result)
    assert "fetch_clickup_task_description" in names  # nosec
    assert "generate_and_send_chart" in names  # nosec
    assert "generate_and_send_card" in names  # nosec
    assert inspect.iscoroutinefunction(
        next(t for t in result if t.__name__ == "fetch_clickup_task_description")
    )  # nosec


def test_agent_utilities_bundle_slack_surface_off_is_date_only() -> None:
    result = agent_utilities_bundle(include_slack_surface=False)
    assert _names(result) == ["get_current_date"]
    assert inspect.iscoroutinefunction(result[0])  # nosec


def test_large_file_bundle_contains_read_and_post_tools() -> None:
    """large_file_bundle should return read, write, edit, and post tools."""
    result = large_file_bundle()

    assert _names(result) == [  # nosec
        "read_staged_file",
        "write_file",
        "edit_file",
        "post_file_to_slack",
    ]
    assert all(inspect.iscoroutinefunction(tool) for tool in result)  # nosec


def test_csv_batch_bundle_is_alias_for_large_file_bundle() -> None:
    """csv_batch_bundle should return the same tools as large_file_bundle."""
    assert _names(csv_batch_bundle()) == _names(large_file_bundle())  # nosec


def test_large_file_bundle_extras_are_appended() -> None:
    """Extra tools passed to large_file_bundle should appear after the defaults."""
    extra = object()
    result = large_file_bundle(extras=[extra])

    assert result[-1] is extra  # nosec
    assert len(result) == 5  # nosec


def test_combine_tool_bundles_flattens_in_order() -> None:
    """Combined bundles should remain flat and ordered."""
    tool_a = object()
    tool_b = object()
    tool_c = object()

    with (
        patch("src.tools.chart_tool.generate_and_send_chart"),
        patch("src.tools.card_tool.generate_and_send_card"),
    ):
        result = combine_tool_bundles(
            [tool_a], [tool_b, tool_c], agent_utilities_bundle()
        )

    assert result[:3] == [tool_a, tool_b, tool_c]  # nosec
    assert "fetch_clickup_task_description" in _names(result)  # nosec


def test_is_safe_skill_name_reexports_shared_guard() -> None:
    """bundles._is_safe_skill_name must be the shared src.utils.skill_name guard.

    Full behavior coverage (traversal, uppercase, whitespace, malformed
    hyphens) lives in tests/src/utils/test_skill_name.py, the single source
    of truth this re-export delegates to.
    """
    from src.utils.skill_name import is_safe_skill_name

    assert _is_safe_skill_name is is_safe_skill_name  # nosec
